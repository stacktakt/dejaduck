// Included in duckdb::duo after the existing hybrid rewrite.
// The passthrough is placed *above* the fully optimized plan. It never
// re-emits SQL for the user's query or computes a second copy of the answer.
struct ExpansionState : ClientContextState {
	std::shared_ptr<Spec> target;
	idx_t query = 0;
	bool planned = false, exhausted = false;
	void reset() {
		target.reset();
		planned = false;
		exhausted = false;
	}
	void QueryEnd(ClientContext &, optional_ptr<ErrorData> error) override {
		if (target && exhausted && !error) {
			auto &e = *target->slot;
			std::lock_guard<std::mutex> lock(e.mutex);
			if (!e.abandoned && target->ranked_limit) {
				// Require strict order, including the first excluded row. If the
				// boundary ties, the two plans can legally choose different keys.
				int64_t previous = NumericLimits<int64_t>::Maximum();
				for (auto &row : e.rows) {
					const auto count = StructValue::GetChildren(row)[1].GetValue<int64_t>();
					if (count >= previous) {
						e.abandoned = true;
						break;
					}
					previous = count;
				}
				if (e.rows.size() > target->ranked_limit) {
					e.rows.pop_back();
				}
				if (e.abandoned) {
					e.release();
					e.cv.notify_all();
				}
			}
			if (!e.abandoned) {
				e.complete = true;
				if (target->trace) {
					fprintf(stderr, "DUCKLAKE_OPTIMIZER exact_fill\n");
				}
				e.cv.notify_all();
			}
		}
		reset();
	}
};
static constexpr const char *STATE_NAME = "ducklake_optimizer.result.capture.v1";
static void PlanCapture(ClientContext &ctx, std::shared_ptr<Spec> spec) {
	auto st = ctx.registered_state->GetOrCreate<ExpansionState>(STATE_NAME);
	st->reset();
	st->query = ctx.transaction.GetActiveQuery();
	st->target = std::move(spec);
	st->planned = true;
}
struct PassResult : PhysicalOperator {
	shared_ptr<ExpansionState> state;
	idx_t qid;
	PassResult(PhysicalPlan &plan, PhysicalOperator &child, shared_ptr<ExpansionState> st)
	    : PhysicalOperator(plan, PhysicalOperatorType::EXTENSION, child.types, child.estimated_cardinality),
	      state(std::move(st)), qid(state->query) {
		children.push_back(child);
	}
	string GetName() const override {
		return "DUCKLAKE_OPTIMIZER_OBSERVE";
	}
	bool RequiresFinalExecute() const override {
		return true;
	}
	// The final output stream must have one consumer, preserving its actual order.
	bool ParallelOperator() const override {
		return false;
	}
	bool live(ExecutionContext &ctx) const {
		return state->target && state->query == qid && ctx.client.transaction.GetActiveQuery() == qid;
	}
	OperatorResultType Execute(ExecutionContext &ctx, DataChunk &input, DataChunk &output, GlobalOperatorState &,
	                           OperatorState &) const override {
		output.Reference(input);
		if (!live(ctx)) {
			return OperatorResultType::NEED_MORE_INPUT;
		}
		auto &s = *state->target;
		auto &e = *s.slot;
		std::lock_guard<std::mutex> lock(e.mutex);
		if (e.abandoned || e.complete) {
			return OperatorResultType::NEED_MORE_INPUT;
		}
		if (e.rows.size() + input.size() > EXACT_ROWS || e.rows.size() + input.size() >= s.limit) {
			e.abandoned = true;
		}
		for (idx_t r = 0; !e.abandoned && r < input.size(); r++) {
			vector<Value> values;
			size_t weight = 384;
			for (idx_t col = 0; col < input.ColumnCount(); col++) {
				auto val = input.GetValue(col, r);
				weight += 192;
				if (!val.IsNull() && val.type().id() == LogicalTypeId::VARCHAR) {
					weight += StringValue::Get(val).size();
				}
				values.push_back(std::move(val));
			}
			if (!e.charge(weight)) {
				e.abandoned = true;
				break;
			}
			e.rows.push_back(Value::STRUCT(s.row, std::move(values)));
		}
		if (s.ranked_limit && e.rows.size() == s.ranked_limit + 1) {
			// The outer LIMIT may stop before FinalExecute.
			state->exhausted = true;
		}
		if (e.abandoned) {
			e.release();
			e.cv.notify_all();
			if (s.trace) {
				fprintf(stderr, "DUCKLAKE_OPTIMIZER exact_skip\n");
			}
		}
		return OperatorResultType::NEED_MORE_INPUT;
	}
	OperatorFinalizeResultType FinalExecute(ExecutionContext &ctx, DataChunk &, GlobalOperatorState &,
	                                        OperatorState &) const override {
		if (live(ctx)) {
			state->exhausted = true;
		}
		return OperatorFinalizeResultType::FINISHED;
	}
};
struct CaptureRoot : LogicalExtensionOperator {
	shared_ptr<ExpansionState> state;
	CaptureRoot(unique_ptr<LogicalOperator> op, shared_ptr<ExpansionState> st) : state(std::move(st)) {
		children.push_back(std::move(op));
		ResolveTypes();
	}
	string GetExtensionName() const override {
		return "ducklake_optimizer";
	}
	string GetName() const override {
		return "DUCKLAKE_OPTIMIZER_OBSERVE";
	}
	bool SupportSerialization() const override {
		return false;
	}
	void ResolveTypes() override {
		types = children[0]->types;
	}
	vector<ColumnBinding> GetColumnBindings() override {
		return children[0]->GetColumnBindings();
	}
	PhysicalOperator &CreatePlan(ClientContext &, PhysicalPlanGenerator &planner) override {
		auto &child = planner.CreatePlan(*children[0]);
		return planner.Make<PassResult>(child, state);
	}
};
static void post_capture(OptimizerExtensionInput &in, unique_ptr<LogicalOperator> &root) {
	auto st = in.context.registered_state->Get<ExpansionState>(STATE_NAME);
	if (!root || !st || !st->target || !st->planned || st->query != in.context.transaction.GetActiveQuery()) {
		return;
	}
	st->planned = false;
	root->ResolveOperatorTypes();
	if (root->types.size() != StructType::GetChildCount(st->target->row)) {
		return;
	}
	for (idx_t i = 0; i < root->types.size(); i++) {
		if (root->types[i] != StructType::GetChildType(st->target->row, i)) {
			return;
		}
	}
	const auto k = st->target->ranked_limit;
	if (k) {
		auto node = root.get();
		while (node->type == LogicalOperatorType::LOGICAL_PROJECTION && node->children.size() == 1) {
			node = node->children[0].get();
		}
		if (node->type != LogicalOperatorType::LOGICAL_TOP_N) {
			return;
		}
		auto &top = node->Cast<LogicalTopN>();
		if (top.limit != k || top.offset != 0 || top.orders.size() != 1 || top.dynamic_filter) {
			return;
		}
		// The extra row is only for proving that the cutoff is unambiguous.
		auto limit = make_uniq<LogicalLimit>(BoundLimitNode::ConstantValue(static_cast<int64_t>(k)), BoundLimitNode());
		top.limit++;
		limit->children.push_back(make_uniq<CaptureRoot>(std::move(root), st));
		limit->ResolveOperatorTypes();
		root = std::move(limit);
		return;
	}
	root = make_uniq<CaptureRoot>(std::move(root), st);
}
static bool plain_result(const LogicalType &type) {
	if (type.HasAlias()) {
		return false;
	}
	switch (type.id()) {
	case LogicalTypeId::VARCHAR:
		return StringType::GetCollation(type).empty();
	case LogicalTypeId::INTEGER:
	case LogicalTypeId::BIGINT:
	case LogicalTypeId::HUGEINT:
	case LogicalTypeId::TINYINT:
	case LogicalTypeId::SMALLINT:
	case LogicalTypeId::UTINYINT:
	case LogicalTypeId::UINTEGER:
	case LogicalTypeId::UBIGINT:
	case LogicalTypeId::USMALLINT:
	case LogicalTypeId::BOOLEAN:
	case LogicalTypeId::DATE:
	case LogicalTypeId::TIMESTAMP:
	case LogicalTypeId::DECIMAL:
	case LogicalTypeId::DOUBLE:
	case LogicalTypeId::FLOAT:
		return true;
	default:
		return false;
	}
}
// A positive list of functions and plan nodes. Double check parsed and
// resolved names, since a macro can expand into unrelated constant expressions.
struct Eligibility {
	ClientContext &ctx;
	string tables, db, identity;
	uint64_t catalog = 0, rows = 0;
	bool ok = true, aggregate = false;
	size_t scans = 0;
	Names ctes;
	Names allowed = {"__cast",
	                 "__try_cast",
	                 "sum",
	                 "count",
	                 "count_star",
	                 "avg",
	                 "min",
	                 "max",
	                 "date_trunc",
	                 "date_part",
	                 "datepart",
	                 "datetrunc",
	                 "year",
	                 "month",
	                 "day",
	                 "dayofmonth",
	                 "dayofweek",
	                 "hour",
	                 "minute",
	                 "second",
	                 "week",
	                 "quarter",
	                 "strftime",
	                 "+",
	                 "-",
	                 "*",
	                 "/",
	                 "//",
	                 "%",
	                 "abs",
	                 "round",
	                 "floor",
	                 "ceil",
	                 "length",
	                 "strlen",
	                 "substring",
	                 "substr",
	                 "lower",
	                 "upper",
	                 "left",
	                 "right",
	                 "trim",
	                 "nullif",
	                 "coalesce",
	                 "like_escape",
	                 "~~",
	                 "!~~",
	                 "~~*",
	                 "!~~*",
	                 "prefix",
	                 "suffix",
	                 "contains",
	                 "regexp_replace",
	                 "regexp_matches",
	                 "concat",
	                 "||",
	                 "greatest",
	                 "least",
	                 "if",
	                 "ifnull",
	                 "isnull",
	                 "=",
	                 "<>",
	                 "!=",
	                 ">=",
	                 "<=",
	                 ">",
	                 "<",
	                 "between",
	                 "not_between",
	                 "in",
	                 "not_in",
	                 "is_null",
	                 "is_not_null",
	                 "not",
	                 "is_distinct_from",
	                 "is_not_distinct_from",
	                 "cast",
	                 "try_cast",
	                 "constant_or_null"};
	void part(const string &v) {
		identity += KeyPart(v);
	}
	void parsed(const ParsedExpression &e) {
		if (!ok) {
			return;
		}
		switch (e.GetExpressionClass()) {
		case EC::SUBQUERY: {
			const auto &sub = e.Cast<SubqueryExpression>();
			if (!sub.Subquery()) {
				ok = false;
				return;
			}
			parsed_node(*sub.Subquery()->node);
			if (sub.GetChild()) {
				parsed(*sub.GetChild());
			}
			return;
		}
		case EC::FUNCTION: {
			auto &f = e.Cast<FunctionExpression>();
			auto n = name(f);
			if (!allowed.count(n) || !f.GetQualifiedName().Schema().empty() ||
			    !f.GetQualifiedName().Catalog().empty() || f.ExportState() ||
			    (f.OrderBy() && !f.OrderBy()->orders.empty())) {
				ok = false;
				return;
			}
			EntryLookupInfo lookup(CatalogType::SCALAR_FUNCTION_ENTRY, f.GetQualifiedName());
			auto entry = Catalog::GetEntry(ctx, lookup, OnEntryNotFound::RETURN_NULL);
			if (!entry || !entry->ParentCatalog().IsSystemCatalog()) {
				ok = false;
				return;
			}
			break;
		}
		case EC::COLUMN_REF:
		case EC::CONSTANT:
		case EC::CASE:
		case EC::CAST:
		case EC::OPERATOR:
		case EC::BETWEEN:
		case EC::COMPARISON:
		case EC::CONJUNCTION:
		case EC::STAR:
			break;
		default:
			ok = false;
			return;
		}
		ParsedExpressionIterator::EnumerateChildren(e, [&](const ParsedExpression &child) { parsed(child); });
	}
	void table_ref(TableRef &ref) {
		if (ref.sample) {
			ok = false;
			return;
		}
		if (ref.type == TableReferenceType::BASE_TABLE) {
			auto &base = ref.Cast<BaseTableRef>();
			if (base.GetQualifiedName().Catalog().empty() && base.GetQualifiedName().Schema().empty() &&
			    ctes.count(StringUtil::Lower(base.Table().GetIdentifierName()))) {
				return;
			}
			EntryLookupInfo lookup(CatalogType::TABLE_ENTRY, base.GetQualifiedName());
			auto t = Catalog::GetEntry(ctx, lookup, OnEntryNotFound::RETURN_NULL);
			if (base.at_clause || !t || t->type != CatalogType::TABLE_ENTRY ||
			    t->ParentCatalog().GetCatalogType() != "ducklake") {
				ok = false;
			}
		} else if (ref.type == TableReferenceType::SUBQUERY) {
			parsed_node(*ref.Cast<SubqueryRef>().subquery->node);
		} else if (ref.type == TableReferenceType::JOIN) {
			auto &j = ref.Cast<JoinRef>();
			if (j.condition) {
				parsed(*j.condition);
			}
			table_ref(*j.left);
			table_ref(*j.right);
		} else {
			ok = false;
		}
	}
	void parsed_node(QueryNode &node) {
		if (node.type != QueryNodeType::SELECT_NODE) {
			ok = false;
			return;
		}
		auto prev_ctes = ctes;
		for (auto &cte : node.cte_map.map) {
			if (!cte.second->query_node) {
				ok = false;
				return;
			}
			parsed_node(*cte.second->query_node);
			ctes.insert(StringUtil::Lower(cte.first.GetIdentifierName()));
		}
		auto &s = node.Cast<SelectNode>();
		if (!s.from_table || s.sample || s.qualify) {
			ok = false;
			return;
		}
		table_ref(*s.from_table);
		for (auto &e : s.select_list) {
			parsed(*e);
		}
		for (auto &e : s.groups.group_expressions) {
			parsed(*e);
		}
		if (s.having) {
			parsed(*s.having);
		}
		if (s.where_clause) {
			parsed(*s.where_clause);
		}
		bool ordered = false, limited = false;
		for (auto &m : s.modifiers) {
			if (m->type == ResultModifierType::ORDER_MODIFIER) {
				ordered = true;
				for (auto &o : m->Cast<OrderModifier>().orders) {
					parsed(*o.expression);
				}
			} else if (m->type == ResultModifierType::LIMIT_MODIFIER) {
				limited = true;
				auto &l = m->Cast<LimitModifier>();
				if (!l.limit || l.limit->GetExpressionClass() != EC::CONSTANT ||
				    l.limit_type != LimitValueType::ROW_COUNT ||
				    (l.offset && l.offset->GetExpressionClass() != EC::CONSTANT)) {
					ok = false;
				}
			} else {
				ok = false;
			}
		}
		if (limited && !ordered) {
			ok = false;
		}
		ctes = std::move(prev_ctes);
	}
	void bound(const Expression &e) {
		if (!ok) {
			return;
		}
		auto cls = e.GetExpressionClass();
		if (cls == EC::BOUND_FUNCTION) {
			auto &f = e.Cast<BoundFunctionExpression>();
			auto &fn = f.Function();
			auto cat = fn.GetCatalogName().GetIdentifierName();
			auto n = StringUtil::Lower(fn.GetName().GetIdentifierName());
			if (!allowed.count(n) || (!cat.empty() && cat != "system") || f.IsVolatile() || !f.IsConsistent()) {
				ok = false;
			}
			part(n);
		} else if (cls == EC::BOUND_AGGREGATE) {
			auto &a = e.Cast<BoundAggregateExpression>();
			auto &fn = a.Function();
			auto cat = fn.GetCatalogName().GetIdentifierName();
			auto n = StringUtil::Lower(fn.GetName().GetIdentifierName());
			static const Names agg = {"avg", "count_star", "count", "sum", "min", "max"};
			if (!agg.count(n) || (!cat.empty() && cat != "system") || a.GetOrderBys()) {
				ok = false;
			}
			if ((n == "sum" || n == "avg") && !a.GetChildren().empty()) {
				auto type = a.GetChildren()[0]->GetReturnType().id();
				if (type == LogicalTypeId::FLOAT || type == LogicalTypeId::DOUBLE) {
					ok = false;
				}
			}
			part(n);
		} else if (cls == EC::BOUND_CONSTANT) {
			part(e.GetReturnType().ToString());
			part(e.ToString());
		} else if (cls != EC::BOUND_COLUMN_REF && cls != EC::BOUND_CASE && cls != EC::BOUND_CONJUNCTION &&
		           cls != EC::BOUND_OPERATOR) {
			ok = false;
		}
		ExpressionIterator::EnumerateChildren(e, [&](const Expression &child) { bound(child); });
	}
	void scan(LogicalGet &g) {
		auto table = g.GetTable();
		if (g.GetName() != "DUCKLAKE_SCAN" || !table || g.at_clause || g.table_filters.HasFilters() ||
		    g.dynamic_filters || g.has_pushed_projection || !g.scan_partition_indices.empty()) {
			ok = false;
			return;
		}
		auto &cat = table->ParentCatalog();
		auto d = cat.GetName().GetIdentifierName(), schema = table->ParentSchema().name.GetIdentifierName(),
		     tbl = table->name.GetIdentifierName();
		if (!simple(d) || !simple(schema) || !simple(tbl) || cat.GetCatalogType() != "ducklake" ||
		    (scans && catalog != cat.GetOid()) || !Transaction::Get(ctx, cat).IsReadOnly() ||
		    Transaction::Get(ctx, cat).active_query.load() == MAXIMUM_QUERY_ID) {
			ok = false;
			return;
		}
		string full = d + "." + schema + "." + tbl;
		if (("," + tables + ",").find("," + full + ",") == string::npos) {
			ok = false;
			return;
		}
		catalog = cat.GetOid();
		db = d;
		scans++;
		rows = MaxValue<uint64_t>(rows, g.EstimateSourceCardinality(ctx));
		part(full);
		part(std::to_string(table->oid));
	}
	void plan(LogicalOperator &op) {
		if (!ok) {
			return;
		}
		using L = LogicalOperatorType;
		switch (op.type) {
		case L::LOGICAL_GET:
			scan(op.Cast<LogicalGet>());
			break;
		case L::LOGICAL_AGGREGATE_AND_GROUP_BY:
			aggregate = true;
			break;
		case L::LOGICAL_FILTER:
		case L::LOGICAL_LIMIT:
		case L::LOGICAL_ORDER_BY:
		case L::LOGICAL_MATERIALIZED_CTE:
		case L::LOGICAL_CTE_REF:
		case L::LOGICAL_PROJECTION:
		case L::LOGICAL_COMPARISON_JOIN:
		case L::LOGICAL_CROSS_PRODUCT:
			break;
		default:
			ok = false;
			return;
		}
		LogicalOperatorVisitor::EnumerateExpressions(op, [&](unique_ptr<Expression> *expr) {
			if (expr && *expr) {
				bound(**expr);
			}
		});
		for (auto &child : op.children) {
			plan(*child);
		}
	}
};
static void expanded(OptimizerExtensionInput &in, unique_ptr<LogicalOperator> &root) {
	auto &ctx = in.context;
	if (!root || Targets().grouped || Targets().final || ctx.GetConnectionType() != ConnectionType::USER) {
		return;
	}
	auto scope = setting(ctx, "ducklake_optimizer_scope");
	if (scope != "session" && scope != "trusted_instance") {
		return;
	}
	auto sql = ctx.GetCurrentQuery(), tables = setting(ctx, "ducklake_optimizer_tables");
	if (sql.empty() || sql.size() > 16384 || tables.empty() || tables.size() > 1024 ||
	    sql.find("__mq_") != string::npos || !setting(ctx, "default_collation").empty() ||
	    BufferManager::GetBufferManager(ctx).GetMaxMemory() < 128ULL * 1024 * 1024) {
		return;
	}
	Parser p(ctx);
	p.ParseQuery(sql);
	if (p.statements.size() != 1 || p.statements[0]->type != StatementType::SELECT_STATEMENT) {
		return;
	}
	auto &stmt = p.statements[0]->Cast<SelectStatement>();
	Eligibility check {ctx, tables};
	check.parsed_node(*stmt.node);
	if (!check.ok) {
		return;
	}
	check.plan(*root);
	if (!check.ok || !check.aggregate || !check.scans || check.scans > 16 || check.identity.size() > 32768 ||
	    root->HasVolatileExpressions() || root->HasSideEffects()) {
		return;
	}
	uint64_t minimum = 0;
	if (!ctx.TryGetCurrentSetting(Identifier("ducklake_optimizer_min_rows"), minimum) || check.rows < minimum ||
	    !canonical_functions(ctx)) {
		return;
	}
	root->ResolveOperatorTypes();
	if (root->types.empty() || root->types.size() > 128) {
		return;
	}
	auto rank = setting(ctx, "ducklake_optimizer_mode") == "shared" ? MatchRankedCount(*root) : RankedCount {};
	if (rank.limit) {
		auto leaf = root.get();
		while (leaf->children.size() == 1) {
			leaf = leaf->children[0].get();
		}
		// Keep the exact scan identity. The validated constant is the only
		// omitted grouping key and is reconstructed from the consumer.
		Eligibility source {ctx, tables};
		source.scan(leaf->Cast<LogicalGet>());
		if (!source.ok || check.scans != 1 || root->types.size() != (rank.label.empty() ? 2U : 3U) ||
		    root->types.back() != LogicalType::BIGINT) {
			return;
		}
		check.identity = source.identity;
		check.part(rank.key);
	}
	child_list_t<LogicalType> cols;
	const size_t skip = rank.label.empty() ? 0 : 1;
	for (size_t i = skip; i < root->types.size(); i++) {
		if (!plain_result(root->types[i])) {
			return;
		}
		cols.emplace_back(Identifier("__mq_c" + std::to_string(i - skip)), root->types[i]);
		check.part(root->types[i].ToString());
	}
	string snap = "ducklake_current_snapshot('" + check.db + "')";
	auto version = snapshot(in, "SELECT * FROM " + snap);
	if (!version.IsValid()) {
		return;
	}
	auto spec = std::make_shared<Spec>();
	auto &s = *spec;
	s.snapshot = version.GetIndex();
	s.catalog = check.catalog;
	s.connection = ctx.GetConnectionId();
	s.database = check.db;
	s.scope = scope;
	s.tables = tables;
	s.mode = setting(ctx, "ducklake_optimizer_mode");
	s.settings = result_settings(ctx);
	s.exact = true;
	s.trace = setting(ctx, "ducklake_optimizer_trace") == "true";
	s.row = LogicalType::STRUCT(std::move(cols));
	check.part(scope);
	check.part(tables);
	check.part(std::to_string(s.catalog));
	check.part(std::to_string(s.snapshot));
	if (scope == "session") {
		check.part(std::to_string(s.connection));
	}
	check.part(s.settings);
	if (!rank.limit) {
		check.part(sql);
	}
	s.ranked_limit = rank.limit;
	s.projection = !rank.label.empty();
	auto &info = *static_cast<Info *>(in.info.get());
	if (!acquire(ctx, info.exact, (rank.limit ? "ranked-v1|" : "expanded|") + check.identity, s)) {
		return;
	}
	if (s.owner) {
		if (s.projection) {
			return;
		}
		PlanCapture(ctx, std::move(spec));
		return;
	}
	Parser compiled(ctx);
	const auto prefix = s.projection ? rank.label + ", " : string();
	compiled.ParseQuery("SELECT " + prefix +
	                    "__mq_item.* FROM (SELECT unnest(ducklake_optimizer_final_read(ver)) AS __mq_item FROM " +
	                    snap + " v(ver)) q" + (rank.limit ? " ORDER BY __mq_item.__mq_c1 DESC" : ""));
	struct Reset {
		~Reset() {
			Targets().final = nullptr;
		}
	} reset;
	Targets().final = &s;
	auto binder = Binder::CreateBinder(ctx, &in.optimizer.binder);
	auto result = binder->Bind(*compiled.statements[0]);
	if (result.types == root->types) {
		root = std::move(result.plan);
	}
}
