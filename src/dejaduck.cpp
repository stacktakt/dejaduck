#define DUCKDB_EXTENSION_MAIN
#include "duckdb.hpp"
#include <array>
#include <functional>
#include "duckdb/catalog/catalog.hpp"
#include "duckdb/catalog/catalog_entry/schema_catalog_entry.hpp"
#include "duckdb/catalog/catalog_entry/table_catalog_entry.hpp"
#include "duckdb/catalog/entry_lookup_info.hpp"
#include "duckdb/execution/execution_context.hpp"
#include "duckdb/execution/expression_executor_state.hpp"
#include "duckdb/execution/physical_operator.hpp"
#include "duckdb/execution/physical_plan_generator.hpp"
#include "duckdb/main/client_context_state.hpp"
#include "duckdb/main/database_manager.hpp"
#include "duckdb/main/settings.hpp"
#include "duckdb/main/extension/extension_loader.hpp"
#include "duckdb/optimizer/optimizer.hpp"
#include "duckdb/optimizer/optimizer_extension.hpp"
#include "duckdb/parser/expression/between_expression.hpp"
#include "duckdb/parser/expression/cast_expression.hpp"
#include "duckdb/parser/expression/columnref_expression.hpp"
#include "duckdb/parser/expression/comparison_expression.hpp"
#include "duckdb/parser/expression/function_expression.hpp"
#include "duckdb/parser/expression/operator_expression.hpp"
#include "duckdb/parser/expression/subquery_expression.hpp"
#include "duckdb/parser/parsed_expression_iterator.hpp"
#include "duckdb/parser/parser.hpp"
#include "duckdb/parser/query_node/select_node.hpp"
#include "duckdb/parser/statement/select_statement.hpp"
#include "duckdb/parser/tableref/basetableref.hpp"
#include "duckdb/parser/tableref/joinref.hpp"
#include "duckdb/parser/tableref/subqueryref.hpp"
#include "duckdb/planner/binder.hpp"
#include "duckdb/planner/expression/bound_aggregate_expression.hpp"
#include "duckdb/planner/expression/bound_columnref_expression.hpp"
#include "duckdb/planner/expression/bound_function_expression.hpp"
#include "duckdb/planner/expression_iterator.hpp"
#include "duckdb/planner/logical_operator_visitor.hpp"
#include "duckdb/planner/operator/logical_aggregate.hpp"
#include "duckdb/planner/operator/logical_explain.hpp"
#include "duckdb/planner/operator/logical_extension_operator.hpp"
#include "duckdb/planner/operator/logical_get.hpp"
#include "duckdb/planner/expression/bound_constant_expression.hpp"
#include "duckdb/planner/operator/logical_limit.hpp"
#include "duckdb/planner/operator/logical_order.hpp"
#include "duckdb/planner/operator/logical_projection.hpp"
#include "duckdb/planner/operator/logical_top_n.hpp"
#include "duckdb/storage/buffer_manager.hpp"
#include "duckdb/transaction/meta_transaction.hpp"
#include "duckdb/transaction/transaction.hpp"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <map>
#include <memory>
#include <mutex>
#include <set>
namespace duckdb {
namespace duo {

using Names = std::set<string>;
using Blocks = std::vector<string>;
using EC = ExpressionClass;
static string join(const Blocks &items, const string &sep = ", ") {
	string s;
	for (auto &x : items) {
		if (!s.empty()) {
			s += sep;
		}
		s += x;
	}
	return s;
}
static string col(const ParsedExpression &e) {
	if (e.GetExpressionClass() != EC::COLUMN_REF || e.Cast<ColumnRefExpression>().ColumnNames().size() != 1) {
		return "";
	}
	return e.ToString();
}
static const FunctionExpression *fn(const ParsedExpression &e) {
	if (e.GetExpressionClass() != EC::FUNCTION) {
		return nullptr;
	}
	auto &f = e.Cast<FunctionExpression>();
	if (!f.GetQualifiedName().Catalog().empty() || !f.GetQualifiedName().Schema().empty() || f.Distinct() ||
	    f.Filter() || f.ExportState() || (f.OrderBy() && !f.OrderBy()->orders.empty())) {
		return nullptr;
	}
	return &f;
}
static string name(const FunctionExpression &f) {
	return StringUtil::Lower(f.FunctionName().GetIdentifierName());
}
static const ParsedExpression &arg(const FunctionExpression &f, size_t i) {
	return f.GetArguments().at(i).GetExpression();
}
struct Tile {
	SelectNode *node;
	string table, date, edge, distinct_id;
	bool shared = false;
	Names dims, aggs;
	bool filtered = false, expanded = false;
	std::map<size_t, string> measures;
};
// Reapply a predicate only to raw keys in the intermediate, never to an aggregate.
// The boundary is deliberately restricted to ISO dates and constant day offsets.
static bool date_literal(const ParsedExpression &e) {
	if (e.GetExpressionClass() != EC::CAST || e.Cast<CastExpression>().Child().GetExpressionClass() != EC::CONSTANT) {
		return false;
	}
	auto str = e.ToString();
	if (str.size() != 26 || str.substr(0, 6) != "CAST('" || str.substr(16) != "' AS DATE)") {
		return false;
	}
	auto v = str.substr(6, 10);
	return v[4] == '-' && v[7] == '-' && v.find_first_not_of("0123456789-") == string::npos;
}
static bool threshold(ClientContext &ctx, const ParsedExpression &e) {
	if (date_literal(e)) {
		return true;
	}
	auto f = fn(e);
	if (!f || (name(*f) != "+" && name(*f) != "-") || f->GetArguments().size() != 2 || !date_literal(arg(*f, 0)) ||
	    arg(*f, 1).GetExpressionClass() != EC::CONSTANT) {
		return false;
	}
	auto n = arg(*f, 1).ToString();
	if (n.empty() || n.size() > 6 || n.find_first_not_of("0123456789") != string::npos) {
		return false;
	}
	EntryLookupInfo lookup(CatalogType::SCALAR_FUNCTION_ENTRY, f->GetQualifiedName());
	auto entry = Catalog::GetEntry(ctx, lookup, OnEntryNotFound::RETURN_NULL);
	return entry && entry->type == CatalogType::SCALAR_FUNCTION_ENTRY && entry->ParentCatalog().IsSystemCatalog();
}
static bool share_filter(Tile &t, ClientContext &ctx) {
	auto &w = *t.node->where_clause;
	string key;
	if (w.GetExpressionClass() == EC::OPERATOR && w.GetExpressionType() == ExpressionType::COMPARE_IN) {
		auto &args = w.Cast<OperatorExpression>().GetChildren();
		if (args.size() < 2 || args.size() > 65) {
			return false;
		}
		key = col(*args[0]);
		for (size_t i = 1; i < args.size(); i++) {
			if (args[i]->GetExpressionClass() != EC::CONSTANT) {
				return false;
			}
		}
		// Only group the complete column when the original GROUP BY requested it.
		bool present = false;
		for (auto &d : t.node->groups.group_expressions) {
			if (col(*d) == key) {
				present = true;
			}
		}
		if (!present) {
			return false;
		}
	} else if (w.GetExpressionClass() == EC::BETWEEN) {
		auto &b = w.Cast<BetweenExpression>();
		key = col(b.Input());
		if (!threshold(ctx, b.LowerBound()) || !threshold(ctx, b.UpperBound())) {
			return false;
		}
		t.date = key;
	} else if (w.GetExpressionClass() == EC::COMPARISON) {
		auto &c = w.Cast<ComparisonExpression>();
		auto kind = w.GetExpressionType();
		if (kind != ExpressionType::COMPARE_GREATERTHAN && kind != ExpressionType::COMPARE_GREATERTHANOREQUALTO &&
		    kind != ExpressionType::COMPARE_LESSTHAN && kind != ExpressionType::COMPARE_LESSTHANOREQUALTO) {
			return false;
		}
		if (!threshold(ctx, c.Right())) {
			return false;
		}
		key = col(c.Left());
		t.date = key;
		t.edge = (kind == ExpressionType::COMPARE_GREATERTHAN || kind == ExpressionType::COMPARE_GREATERTHANOREQUALTO)
		             ? "max"
		             : "min";
	} else {
		return false;
	}
	if (key.empty()) {
		return false;
	}
	t.filtered = true;
	t.dims.insert(key);
	return true;
}
static bool read_tile(Tile &t, ClientContext &ctx) {
	auto &s = *t.node;
	if (StringUtil::Lower(s.ToString()).find("__mq_") != string::npos) {
		return false;
	}
	if (s.having || s.qualify || s.sample || !s.from_table || s.from_table->type != TableReferenceType::BASE_TABLE ||
	    !s.from_table->alias.empty() || s.from_table->sample || s.groups.grouping_sets.size() > 1 ||
	    !s.cte_map.map.empty()) {
		return false;
	}
	t.table = s.from_table->ToString();
	if (t.table.find("__mq_") != string::npos) {
		return false;
	}
	if (s.where_clause && !(t.shared && share_filter(t, ctx))) {
		auto &w = *s.where_clause;
		if (w.GetExpressionType() != ExpressionType::COMPARE_EQUAL || w.GetExpressionClass() != EC::COMPARISON) {
			return false;
		}
		auto &cmp = w.Cast<ComparisonExpression>();
		auto key = col(cmp.Left());
		auto lit = StringUtil::Lower(cmp.Right().ToString());
		bool simple_slice = t.expanded && cmp.Right().GetExpressionClass() == EC::CONSTANT && !key.empty() &&
		                    std::any_of(s.groups.group_expressions.begin(), s.groups.group_expressions.end(),
		                                [&](const unique_ptr<ParsedExpression> &g) { return col(*g) == key; });
		if (!simple_slice && (key.empty() || (lit != "true" && lit != "false" && lit != "cast('t' as boolean)" &&
		                                      lit != "cast('f' as boolean)"))) {
			return false;
		}
		t.dims.insert(key);
		t.filtered = true;
	}
	Names projected;
	for (auto &d : s.groups.group_expressions) {
		auto key = col(*d);
		if (key.empty()) {
			auto f = fn(*d);
			if (!f || name(*f) != "date_trunc" || f->GetArguments().size() != 2 ||
			    arg(*f, 0).GetExpressionClass() != EC::CONSTANT) {
				return false;
			}
			key = col(arg(*f, 1));
			if (key.empty()) {
				return false;
			}
		}
		projected.insert(d->ToString());
		t.dims.insert(key);
	}
	for (size_t i = 0; i < s.select_list.size(); i++) {
		auto &e = *s.select_list[i];
		if (projected.count(e.ToString())) {
			continue;
		}
		if (t.shared && !t.edge.empty() && e.GetExpressionClass() == EC::FUNCTION) {
			auto &a = e.Cast<FunctionExpression>();
			if (name(a) == "count" && a.Distinct()) {
				if (!e.HasAlias() || !a.GetQualifiedName().Catalog().empty() ||
				    !a.GetQualifiedName().Schema().empty() || a.ExportState() || a.Filter() ||
				    (a.OrderBy() && !a.OrderBy()->orders.empty()) || a.GetArguments().size() != 1 ||
				    !t.distinct_id.empty() || s.groups.group_expressions.size() > 1) {
					return false;
				}
				t.distinct_id = col(arg(a, 0));
				if (t.distinct_id.empty() || t.dims.count(t.distinct_id)) {
					return false;
				}
				for (auto &d : s.groups.group_expressions) {
					if (col(*d).empty() || col(*d) == t.date) {
						return false;
					}
				}
				auto key = "count(" + t.distinct_id + ")";
				t.measures[i] = key;
				t.aggs.insert(key);
				continue;
			}
		}
		auto f = fn(e);
		if (f && name(*f) == "/" && f->GetArguments().size() == 2) {
			auto denom = fn(arg(*f, 1));
			if (!denom || name(*denom) != "nullif" || denom->GetArguments().size() != 2 ||
			    arg(*denom, 0).GetExpressionClass() != EC::CONSTANT ||
			    arg(*denom, 1).GetExpressionClass() != EC::CONSTANT) {
				return false;
			}
			f = fn(arg(*f, 0));
		}
		if (t.expanded && f && name(*f) == "count_star" && f->GetArguments().empty() && e.HasAlias() &&
		    name(e.Cast<FunctionExpression>()) == "count_star") {
			t.aggs.insert("count(*)");
			t.measures[i] = "count(*)";
			continue;
		}
		if (!f || !e.HasAlias() || (name(*f) != "sum" && name(*f) != "count") || f->GetArguments().size() != 1 ||
		    col(arg(*f, 0)).empty()) {
			return false;
		}
		string key = name(*f) + "(" + col(arg(*f, 0)) + ")";
		t.aggs.insert(key);
		t.measures[i] = key;
	}
	return !t.aggs.empty() && (t.distinct_id.empty() || t.measures.size() == 1);
}
// Cache only bounded, complete grouped states. One slot holds at most 512
// rows under a conservative weight limit, including in-flight producers.
constexpr size_t MAX_ROWS = 512, MAX_BYTES = 512ULL * 1024, SLOTS = 16;
// A separate final-answer pool prevents exact hits from displacing grouped inputs.
// Its byte counter includes in-flight producers. A full pool declines new rows.
constexpr size_t EXACT_ROWS = 1000, EXACT_BYTES = 8ULL * 1024 * 1024, EXACT_SLOTS = 32, EXPANDED_SLOTS = 128;
struct Entry {
	string origin;
	Names dimensions;
	std::map<string, string> columns;
	LogicalType row_type;
	size_t max_bytes = MAX_BYTES;
	std::shared_ptr<std::atomic<size_t>> budget;
	// Account for key and bookkeeping even on a refused or cancelled entry.
	size_t overhead = 0;
	uint64_t touch = 0;
	bool charge(size_t bytes) {
		if (bytes > max_bytes - weight) {
			return false;
		}
		if (budget && budget->fetch_add(bytes) + bytes > EXACT_BYTES) {
			budget->fetch_sub(bytes);
			return false;
		}
		weight += bytes;
		return true;
	}
	void release() {
		if (budget) {
			budget->fetch_sub(weight);
		}
		weight = 0;
		rows.clear();
	}
	~Entry() {
		release();
		if (budget) {
			budget->fetch_sub(overhead);
		}
	}
	std::mutex mutex;
	std::condition_variable cv;
	bool complete = false, abandoned = false;
	// Protected by mutex. Never combine chunks from different executions.
	optional_idx capture_query;
	idx_t expected_rows = 0;
	size_t weight = 0;
	vector<Value> rows;
};
struct Pool {
	uint64_t clock = 0;
	std::shared_ptr<std::atomic<size_t>> budget;
	size_t capacity;
	explicit Pool(bool exact = false, size_t cap = SLOTS) : capacity(cap) {
		if (exact) {
			budget = std::make_shared<std::atomic<size_t>>(0);
		}
	}
	std::mutex mutex;
	std::map<string, std::shared_ptr<Entry>> entries;
	std::shared_ptr<Entry> acquire(const string &key, bool &producer, bool expanded, bool lookup_only) {
		std::lock_guard<std::mutex> lock(mutex);
		auto it = entries.find(key);
		if (it != entries.end()) {
			std::lock_guard<std::mutex> item(it->second->mutex);
			if (!it->second->abandoned) {
				it->second->touch = ++clock;
				return it->second;
			}
		}
		if (lookup_only) {
			return {};
		}
		entries.erase(key);
		// Room for more small answers without increasing the retained byte budget.
		auto slots = budget ? (expanded ? EXPANDED_SLOTS : EXACT_SLOTS) : capacity;
		size_t overhead = budget && expanded ? key.size() + 1024 : 0;
		if (overhead > MAX_BYTES) {
			return {};
		}
		while (entries.size() >= slots || (budget && budget->load() > EXACT_BYTES - MAX_BYTES - overhead)) {
			auto idle = entries.end();
			for (auto i = entries.begin(); i != entries.end(); ++i) {
				if (i->second.use_count() != 1) {
					continue;
				}
				if (idle == entries.end() || i->second->touch < idle->second->touch) {
					idle = i;
				}
				if (!budget) {
					break; // Preserve the original grouped admission policy.
				}
			}
			if (idle == entries.end()) {
				return {};
			}
			entries.erase(idle);
		}
		producer = true;
		auto entry = std::make_shared<Entry>();
		entry->touch = ++clock;
		entry->budget = budget;
		if (overhead) {
			if (budget->fetch_add(overhead) + overhead > EXACT_BYTES) {
				budget->fetch_sub(overhead);
				return {};
			}
			entry->overhead = overhead;
		}
		entries[key] = entry;
		return entry;
	}
};
struct Info : OptimizerExtensionInfo {
	Pool grouped;
	// Two frequency tables. Limit each to 4 MiB of estimated state and 4096 rows.
	Pool ranges {false, 2};
	std::mutex history_mutex;
	std::map<string, string> first_boundary;
	bool observed_other(const string &source, const string &boundary, bool lookup_only) {
		std::lock_guard<std::mutex> guard(history_mutex);
		auto it = first_boundary.find(source);
		if (it != first_boundary.end()) {
			return it->second != boundary;
		}
		if (lookup_only) {
			return false;
		}
		if (first_boundary.size() >= 32) {
			first_boundary.erase(first_boundary.begin());
		}
		first_boundary.emplace(source, boundary);
		return false;
	}
	Pool exact {true};
};
struct Lease {
	std::shared_ptr<Entry> slot;
	void abandon() {
		std::lock_guard<std::mutex> lock(slot->mutex);
		if (!slot->complete) {
			slot->abandoned = true;
			slot->release();
			slot->cv.notify_all();
		}
	}
	~Lease() {
		abandon();
	}
};
struct Spec : FunctionData {
	std::shared_ptr<Entry> slot;
	std::shared_ptr<Lease> owner;
	uint64_t snapshot, catalog, connection;
	LogicalType row;
	string scope, tables, database;
	bool trace = false, exact = false, rollup = false, histogram = false;
	size_t limit = EXACT_ROWS + 1;
	idx_t ranked_limit = 0;
	bool projection = false;
	bool lookup_only = false;
	string mode, settings;
	bool SupportStatementCache() const override {
		return false;
	}
	unique_ptr<FunctionData> Copy() const override {
		return make_uniq<Spec>(*this);
	}
	bool Equals(const FunctionData &other) const override {
		return slot == other.Cast<Spec>().slot;
	}
};
// Only visible while binding the internal functions on this thread.
struct BindTargets {
	Spec *grouped = nullptr;
	Spec *final = nullptr;
};
static BindTargets &Targets() {
	static thread_local BindTargets targets;
	return targets;
}
static string setting(ClientContext &c, const char *key) {
	Value val;
	if (!c.TryGetCurrentSetting(Identifier(key), val) || val.IsNull()) {
		return "";
	}
	return val.ToString();
}
// Prefix each field with its byte count. SQL and user settings may contain any delimiter.
static string KeyPart(const string &value) {
	return std::to_string(value.size()) + ":" + value;
}
static string result_settings(ClientContext &ctx) {
	// Read built-in flags by index on DuckDB 2.0.1. Still check the current
	// values at both planning and replay, including changes inside a transaction.
	string key;
	key.reserve(160);
	for (auto flag :
	     {Settings::Get<IntegerDivisionSetting>(ctx), Settings::Get<IeeeFloatingPointOpsSetting>(ctx),
	      Settings::Get<ErrorOnDivisionByZeroSetting>(ctx), Settings::Get<PreserveInsertionOrderSetting>(ctx),
	      Settings::Get<OldImplicitCastingSetting>(ctx), Settings::Get<OrderByNonIntegerLiteralSetting>(ctx),
	      Settings::Get<ScalarSubqueryErrorOnMultipleRowsSetting>(ctx)}) {
		key += flag ? "1:1" : "1:0";
	}
	for (auto k : {"default_order", "default_null_order", "default_collation", "TimeZone", "Calendar", "search_path",
	               "schema", "threads", "enable_strict_casts"}) {
		key += KeyPart(setting(ctx, k));
	}
	return key;
}
static unique_ptr<FunctionData> bind_final_read(BindScalarFunctionInput &in) {
	if (!Targets().final || Targets().final->owner) {
		throw BinderException("internal optimizer function");
	}
	in.GetBoundFunction().SetReturnType(LogicalType::LIST(Targets().final->row));
	return Targets().final->Copy();
}
static unique_ptr<FunctionData> bind_final_capture(BindScalarFunctionInput &) {
	if (!Targets().final || !Targets().final->owner) {
		throw BinderException("internal optimizer function");
	}
	return Targets().final->Copy();
}
static unique_ptr<FunctionData> bind_read(BindScalarFunctionInput &in) {
	if (!Targets().grouped || Targets().grouped->owner) {
		throw BinderException("internal optimizer function");
	}
	in.GetBoundFunction().SetReturnType(LogicalType::LIST(Targets().grouped->row));
	return Targets().grouped->Copy();
}
static unique_ptr<FunctionData> bind_capture(BindScalarFunctionInput &in) {
	if (!Targets().grouped || !Targets().grouped->owner) {
		throw BinderException("internal optimizer function");
	}
	return Targets().grouped->Copy();
}
static const Spec &spec_of(ExpressionState &st) {
	return st.expr.Cast<BoundFunctionExpression>().BindInfo()->Cast<Spec>();
}
static void verify(const Spec &s, ClientContext &ctx, uint64_t version) {
	auto &cat = Catalog::GetCatalog(ctx, Identifier(s.database));
	if (cat.GetOid() != s.catalog || ctx.GetConnectionId() != s.connection || version != s.snapshot ||
	    !Transaction::Get(ctx, cat).IsReadOnly() || setting(ctx, "dejaduck_scope") != s.scope ||
	    setting(ctx, "dejaduck_tables") != s.tables || setting(ctx, "dejaduck_mode") != s.mode ||
	    (s.exact && result_settings(ctx) != s.settings)) {
		throw InvalidInputException("optimizer context changed, rebind the statement");
	}
}
static void read_state(DataChunk &in, ExpressionState &st, Vector &out) {
	auto &s = spec_of(st);
	for (idx_t i = 0; i < in.size(); i++) {
		verify(s, st.GetContext(), in.data[0].GetValue(i).GetValue<uint64_t>());
		out.SetValue(i, Value::LIST(s.row, s.slot->rows));
	}
	if (s.trace) {
		fprintf(stderr, "DEJADUCK %shit\n",
		        s.projection  ? "projection_"
		        : s.exact     ? "exact_"
		        : s.histogram ? "range_"
		        : s.rollup    ? "rollup_"
		                      : "");
	}
}
// A volatile predicate observes the grouped rows in the original transaction.
// A partial result, including short-circuited LIMIT, can never become a hit.
static void capture(DataChunk &in, ExpressionState &st, Vector &out) {
	auto &s = spec_of(st);
	for (idx_t i = 0; i < in.size(); i++) {
		out.SetValue(i, Value::BOOLEAN(true));
	}
	if (!in.size()) {
		return;
	}
	verify(s, st.GetContext(), in.data[2].GetValue(0).GetValue<uint64_t>());
	auto &e = *s.slot;
	std::lock_guard<std::mutex> lock(e.mutex);
	if (e.abandoned || e.complete) {
		return;
	}
	auto expected = in.data[1].GetValue(0).GetValue<int64_t>();
	const auto query = st.GetContext().transaction.GetActiveQuery();
	if (expected > 0 && !e.capture_query.IsValid() && query != MAXIMUM_QUERY_ID) {
		e.capture_query = query;
		e.expected_rows = static_cast<idx_t>(expected);
	}
	if (expected <= 0 || !e.capture_query.IsValid() || e.capture_query.GetIndex() != query ||
	    e.expected_rows != static_cast<idx_t>(expected) || e.rows.size() + in.size() > e.expected_rows ||
	    expected > int64_t(s.exact       ? EXACT_ROWS
	                       : s.histogram ? 4096
	                                     : MAX_ROWS) ||
	    (s.exact && size_t(expected) >= s.limit) || in.data[0].GetType() != s.row) {
		e.abandoned = true;
	}
	for (idx_t i = 0; !e.abandoned && i < in.size(); i++) {
		auto item = in.data[0].GetValue(i);
		size_t bytes = 384;
		for (auto &x : StructValue::GetChildren(item)) {
			bytes += 192;
			if (!x.IsNull() && x.type() == LogicalType::VARCHAR) {
				bytes += StringValue::Get(x).size();
			}
		}
		if (!e.charge(bytes)) {
			e.abandoned = true;
			break;
		}
		e.rows.push_back(std::move(item));
	}
	if (e.abandoned) {
		e.release();
		e.cv.notify_all();
		if (s.trace) {
			fprintf(stderr, "DEJADUCK %sskip\n", s.exact ? "exact_" : "");
		}
	} else if (int64_t(e.rows.size()) == expected) {
		e.complete = true;
		e.cv.notify_all();
		if (s.trace) {
			fprintf(stderr, "DEJADUCK %sfill\n", s.exact ? "exact_" : "");
		}
	}
}
// Bind the DuckLake snapshot function in the requesting transaction. Refuse
// any other function shape. Execution also rechecks the version.
static optional_idx snapshot(OptimizerExtensionInput &in, const string &query) {
	Parser p(in.context);
	p.ParseQuery(query);
	auto binder = Binder::CreateBinder(in.context, &in.optimizer.binder);
	auto bound = binder->Bind(*p.statements[0]);
	auto op = bound.plan.get();
	while (op->children.size() == 1) {
		op = op->children[0].get();
	}
	if (op->type != LogicalOperatorType::LOGICAL_GET) {
		return {};
	}
	auto &g = op->Cast<LogicalGet>();
	auto &f = g.function;
	if (g.GetName() != "DUCKLAKE_CURRENT_SNAPSHOT" || !f.function || f.init_local || g.returned_types.size() != 1 ||
	    g.returned_types[0] != LogicalType::UBIGINT) {
		return {};
	}
	vector<idx_t> projections;
	TableFunctionInitInput init(g.bind_data.get(), vector<column_t> {0}, projections, nullptr);
	auto state = f.init_global ? f.init_global(in.context, init) : nullptr;
	TableFunctionInput args(g.bind_data.get(), nullptr, state.get());
	DataChunk result;
	result.Initialize(in.context, g.returned_types);
	f.function(in.context, args, result);
	if (result.size() != 1 || result.GetValue(0, 0).IsNull()) {
		return {};
	}
	return optional_idx(result.GetValue(0, 0).GetValue<uint64_t>());
}
// Only memoize a pinned snapshot within a single explicit read transaction.
// On every lookup rewrite() still validates the read-only scan and system functions.
// Retain one identity per connection and never carry it across transaction boundaries.
struct PinnedSnapshot : ClientContextState {
	transaction_t transaction_id = 0;
	idx_t catalog_id = 0;
	string database;
	optional_idx version;
	void TransactionCommit(MetaTransaction &, ClientContext &) override {
		version = optional_idx();
	}
	void TransactionRollback(MetaTransaction &, ClientContext &) override {
		version = optional_idx();
	}
};
static optional_idx SmallQuerySnapshot(OptimizerExtensionInput &in, const string &db, idx_t catalog_id,
                                       const string &sql) {
	auto &ctx = in.context;
	if (ctx.transaction.IsAutoCommit()) {
		return snapshot(in, sql);
	}
	auto &transaction = MetaTransaction::Get(ctx);
	auto memo = ctx.registered_state->GetOrCreate<PinnedSnapshot>("dejaduck.pinned_snapshot.v1");
	if (memo->version.IsValid() && memo->transaction_id == transaction.global_transaction_id &&
	    memo->catalog_id == catalog_id && memo->database == db) {
		return memo->version;
	}
	auto version = snapshot(in, sql);
	if (version.IsValid()) {
		memo->database = db;
		memo->transaction_id = transaction.global_transaction_id;
		memo->catalog_id = catalog_id;
		memo->version = version;
	}
	return version;
}
static bool simple(const string &s) {
	return !s.empty() && s.size() <= 80 &&
	       s.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789") == string::npos;
}
// Verify bound column identity. Reject extra filters, views with projections,
// macros expanding into other measures, secure views and multi-source plans.
static bool shape_ok(LogicalOperator &root, LogicalGet &g, const Tile &t) {
	bool aggregate = false, filter = false;
	auto op = &root;
	Names bound;
	while (op != &g) {
		if (op->children.size() != 1) {
			return false;
		}
		switch (op->type) {
		case LogicalOperatorType::LOGICAL_LIMIT:
		case LogicalOperatorType::LOGICAL_ORDER_BY:
		case LogicalOperatorType::LOGICAL_PROJECTION:
			if (aggregate) {
				return false;
			}
			break;
		case LogicalOperatorType::LOGICAL_FILTER:
			// Binding can split a single parsed BETWEEN into two predicates.
			if (filter || !aggregate ||
			    (op->expressions.size() != 1 &&
			     !(t.shared && !t.date.empty() && t.node->where_clause &&
			       t.node->where_clause->GetExpressionClass() == EC::BETWEEN && op->expressions.size() == 2))) {
				return false;
			}
			filter = true;
			break;
		case LogicalOperatorType::LOGICAL_AGGREGATE_AND_GROUP_BY: {
			if (aggregate) {
				return false;
			}
			aggregate = true;
			auto &a = op->Cast<LogicalAggregate>();
			if (a.grouping_sets.size() > 1 || !a.grouping_functions.empty()) {
				return false;
			}
			for (auto &expr : a.expressions) {
				if (expr->GetExpressionClass() != EC::BOUND_AGGREGATE) {
					return false;
				}
				auto &e = expr->Cast<BoundAggregateExpression>();
				auto &children = e.GetChildren();
				if (t.expanded && e.Function().GetName().GetIdentifierName() == "count_star" && children.empty() &&
				    !e.IsDistinct() && !e.GetFilter() && !e.GetOrderBys() &&
				    (e.Function().GetCatalogName().empty() ||
				     e.Function().GetCatalogName().GetIdentifierName() == "system")) {
					bound.insert("count(*)");
					continue;
				}
				if (e.IsDistinct() != !t.distinct_id.empty() || e.GetFilter() || e.GetOrderBys() ||
				    children.size() != 1 || children[0]->GetExpressionClass() != EC::BOUND_COLUMN_REF) {
					return false;
				}
				auto &ref = children[0]->Cast<BoundColumnRefExpression>();
				auto &b = ref.Binding();
				if (ref.Depth() || b.table_index != g.table_index ||
				    b.column_index.GetIndex() >= g.GetColumnIds().size()) {
					return false;
				}
				auto &id = g.GetColumnIds()[b.column_index.GetIndex()];
				if (!id.HasPrimaryIndex() || id.GetPrimaryIndex() >= g.names.size()) {
					return false;
				}
				auto fn = e.Function().GetName().GetIdentifierName();
				auto catalog = e.Function().GetCatalogName().GetIdentifierName();
				if (!catalog.empty() && catalog != "system") {
					return false;
				}
				bound.insert(StringUtil::Lower(fn + "(" + g.names[id.GetPrimaryIndex()].GetIdentifierName() + ")"));
			}
			break;
		}
		default:
			return false;
		}
		op = op->children[0].get();
	}
	if (!aggregate || filter != t.filtered || g.table_filters.HasFilters() || g.dynamic_filters ||
	    g.has_pushed_projection || !g.scan_partition_indices.empty()) {
		return false;
	}
	for (auto &a : t.aggs) {
		if (!bound.count(StringUtil::Lower(a))) {
			return false;
		}
	}
	return bound.size() == t.aggs.size();
}
// A macro can expand to a valid bound aggregate plus an extra projection.
// Rebinding that name for both levels would apply the projection twice.
// Require the same system functions that the rewrite was designed for.
static bool canonical_functions(ClientContext &ctx) {
	auto system_function = [&](const char *fn, CatalogType expected) {
		auto kind = expected == CatalogType::TABLE_FUNCTION_ENTRY ? expected : CatalogType::SCALAR_FUNCTION_ENTRY;
		EntryLookupInfo lookup(kind, QualifiedName(Identifier(fn)));
		auto entry = Catalog::GetEntry(ctx, lookup, OnEntryNotFound::RETURN_NULL);
		return entry && entry->type == expected && entry->ParentCatalog().IsSystemCatalog();
	};
	using T = CatalogType;
	return system_function("sum", T::AGGREGATE_FUNCTION_ENTRY) &&
	       system_function("count", T::AGGREGATE_FUNCTION_ENTRY) &&
	       system_function("date_trunc", T::SCALAR_FUNCTION_ENTRY) && system_function("nullif", T::MACRO_ENTRY) &&
	       system_function("/", T::SCALAR_FUNCTION_ENTRY) && system_function("//", T::SCALAR_FUNCTION_ENTRY) &&
	       system_function("ducklake_current_snapshot", T::TABLE_FUNCTION_ENTRY) &&
	       system_function("dejaduck_capture", T::SCALAR_FUNCTION_ENTRY) &&
	       system_function("dejaduck_read", T::SCALAR_FUNCTION_ENTRY) &&
	       system_function("dejaduck_final_capture", T::SCALAR_FUNCTION_ENTRY) &&
	       system_function("dejaduck_final_read", T::SCALAR_FUNCTION_ENTRY);
}
// Do not let duplicate readers block a connection indefinitely. A timeout
// leaves the request on its original bound plan. Never publish partial output.
static bool acquire(ClientContext &ctx, Pool &pool, const string &key, Spec &spec) {
	bool producer = false;
	spec.slot = pool.acquire(key, producer, spec.mode == "expanded" || spec.mode == "shared", spec.lookup_only);
	if (!spec.slot) {
		return false;
	}
	if (producer) {
		spec.owner = std::make_shared<Lease>();
		spec.owner->slot = spec.slot;
		return true;
	}
	auto &e = *spec.slot;
	std::unique_lock<std::mutex> lock(e.mutex);
	if (spec.lookup_only) {
		return e.complete;
	}
	for (int i = 0; i < 20 && !e.complete && !e.abandoned; i++) {
		ctx.BlockingInterruptCheck();
		e.cv.wait_for(lock, std::chrono::milliseconds(5));
	}
	return e.complete;
}
// Map explicit order terms back to the result columns. Reapply the order after
// both capture and replay, independent of the order in which chunks arrive.
static bool final_shape(SelectNode &s, Spec &spec, Blocks &names, string &order, const vector<LogicalType> &types) {
	if (types.size() != s.select_list.size() || types.empty()) {
		return false;
	}
	child_list_t<LogicalType> columns;
	std::map<string, string> aliases;
	for (size_t i = 0; i < types.size(); i++) {
		auto &expr = *s.select_list[i];
		auto name = expr.HasAlias() ? expr.GetAlias().GetIdentifierName() : col(expr);
		auto field = "__mq_c" + std::to_string(i);
		if (!name.empty() && !aliases.emplace(StringUtil::Lower(name), std::to_string(i + 1)).second) {
			return false;
		}
		names.push_back(field);
		columns.emplace_back(Identifier(field), types[i]);
	}
	spec.row = LogicalType::STRUCT(std::move(columns));
	Blocks ordering;
	for (auto &m : s.modifiers) {
		if (m->type == ResultModifierType::LIMIT_MODIFIER) {
			auto count = m->Cast<LimitModifier>().limit->ToString();
			if (count.empty() || count.find_first_not_of("0123456789") != string::npos) {
				return false;
			}
			if (count.size() <= 9) {
				spec.limit = std::stoul(count);
			}
			if (!spec.limit) {
				return false;
			}
		} else if (m->type == ResultModifierType::ORDER_MODIFIER) {
			for (auto &o : m->Cast<OrderModifier>().orders) {
				auto it = aliases.find(StringUtil::Lower(col(*o.expression)));
				if (it == aliases.end()) {
					return false;
				}
				string term = it->second;
				if (o.type == OrderType::ASCENDING) {
					term += " ASC";
				}
				if (o.type == OrderType::DESCENDING) {
					term += " DESC";
				}
				if (o.null_order == OrderByNullType::NULLS_FIRST) {
					term += " NULLS FIRST";
				}
				if (o.null_order == OrderByNullType::NULLS_LAST) {
					term += " NULLS LAST";
				}
				ordering.push_back(term);
			}
		}
	}
	if (!ordering.empty()) {
		order = " ORDER BY " + join(ordering);
	}
	return true;
}
// Only normalize a single, verified base table. Complex cases keep the
// original plan and are considered separately by the exact-answer path.
static bool normalize_grouped(ClientContext &ctx, SelectNode &s, TableCatalogEntry &table) {
	if (!s.from_table || s.from_table->type != TableReferenceType::BASE_TABLE || !s.cte_map.map.empty() ||
	    !s.from_table->column_name_alias.empty() || s.from_table->sample || s.having || s.qualify) {
		return false;
	}
	auto &ref = s.from_table->Cast<BaseTableRef>();
	if (ref.at_clause) {
		return false;
	}
	EntryLookupInfo lookup(CatalogType::TABLE_ENTRY, ref.GetQualifiedName());
	auto resolved = Catalog::GetEntry(ctx, lookup, OnEntryNotFound::RETURN_NULL);
	if (!resolved || resolved.get() != &table) {
		return false;
	}
	auto qualifier = ref.alias.empty() ? ref.Table() : ref.alias;
	auto schema = table.ParentSchema().name;
	if (!simple(schema.GetIdentifierName()) || !simple(table.name.GetIdentifierName())) {
		return false;
	}
	auto ordinal = [&](ParsedExpression &expr) -> size_t {
		if (expr.GetExpressionClass() != EC::CONSTANT) {
			return 0;
		}
		auto str = expr.ToString();
		return !str.empty() && str.size() < 4 && str.find_first_not_of("0123456789") == string::npos ? std::stoul(str)
		                                                                                             : 0;
	};
	bool ok = true;
	std::function<void(ParsedExpression &)> visit = [&](ParsedExpression &e) {
		if (e.GetExpressionClass() == EC::SUBQUERY || e.GetExpressionClass() == EC::WINDOW) {
			ok = false;
			return;
		}
		if (e.GetExpressionClass() == EC::COLUMN_REF) {
			auto &names = e.Cast<ColumnRefExpression>().ColumnNamesMutable();
			if (names.size() == 2 && names[0] == qualifier) {
				names.erase(names.begin());
			}
			if (names.size() != 1 || !simple(names[0].GetIdentifierName())) {
				ok = false;
			}
		}
		ParsedExpressionIterator::EnumerateChildren(e, [&](ParsedExpression &child) { visit(child); });
	};
	for (auto &expr : s.select_list) {
		visit(*expr);
	}
	if (s.where_clause) {
		visit(*s.where_clause);
	}
	for (auto &expr : s.groups.group_expressions) {
		auto i = ordinal(*expr);
		if (i && i <= s.select_list.size()) {
			expr = s.select_list[i - 1]->Copy();
			expr->ClearAlias();
		}
		visit(*expr);
	}
	for (auto &m : s.modifiers) {
		if (m->type == ResultModifierType::ORDER_MODIFIER) {
			for (auto &o : m->Cast<OrderModifier>().orders) {
				auto i = ordinal(*o.expression);
				if (i && i <= s.select_list.size()) {
					auto &field = *s.select_list[i - 1];
					if (field.HasAlias() && simple(field.GetAlias().GetIdentifierName())) {
						o.expression = make_uniq<ColumnRefExpression>(field.GetAlias());
					} else if (!field.HasAlias() && field.GetExpressionClass() == EC::COLUMN_REF) {
						o.expression = field.Copy();
					} else {
						return false;
					}
				}
				if (o.expression->GetExpressionClass() != EC::COLUMN_REF ||
				    o.expression->Cast<ColumnRefExpression>().IsQualified()) {
					return false;
				}
			}
		}
	}
	ref.alias = Identifier();
	ref.SetQualifiedName(Identifier(), schema, table.name);
	return ok;
}

// Only consume completed immutable states. Map by measure name, not position.
// A grouped count distinct is never additive. Its state lives in a separate pool.
static std::shared_ptr<Entry> rollup(Pool &pool, const string &origin, const Tile &t) {
	std::lock_guard<std::mutex> lock(pool.mutex);
	std::shared_ptr<Entry> best;
	for (auto &pair : pool.entries) {
		auto &e = *pair.second;
		std::lock_guard<std::mutex> guard(e.mutex);
		if (!e.complete || e.abandoned || e.origin != origin ||
		    (e.dimensions.size() == t.dims.size() && e.columns.size() == t.aggs.size()) ||
		    !std::includes(e.dimensions.begin(), e.dimensions.end(), t.dims.begin(), t.dims.end())) {
			continue;
		}
		bool all = true;
		for (auto &a : t.aggs) {
			if (!e.columns.count(a)) {
				all = false;
			}
		}
		if (all && (!best || e.rows.size() < best->rows.size())) {
			best = pair.second;
		}
	}
	if (best) {
		best->touch = ++pool.clock;
	}
	return best;
}
#include "ranked.hpp"
#include "expanded.hpp"
#include "summaries.hpp"
static void rewrite(OptimizerExtensionInput &in, unique_ptr<LogicalOperator> &root, bool exact_only = false,
                    bool explain = false) {
	if (!root || in.context.GetConnectionType() != ConnectionType::USER) {
		return;
	}
	auto scope = setting(in.context, "dejaduck_scope");
	if (scope != "session" && scope != "trusted_instance") {
		return;
	}
	auto op = root.get();
	while (op->children.size() == 1) {
		op = op->children[0].get();
	}
	if (op->type != LogicalOperatorType::LOGICAL_GET || Targets().grouped || Targets().final) {
		return;
	}
	auto &g = op->Cast<LogicalGet>();
	if (g.at_clause || g.GetName() != "DUCKLAKE_SCAN") {
		return;
	}
	auto table = g.GetTable();
	if (!table) {
		return;
	}
	auto &cat = table->ParentCatalog();
	if (cat.GetCatalogType() != "ducklake" || !Transaction::Get(in.context, cat).IsReadOnly()) {
		return;
	}
	if (Transaction::Get(in.context, cat).active_query.load() == MAXIMUM_QUERY_ID) {
		return;
	}
	auto sql = in.context.GetCurrentQuery();
	if (StringUtil::Lower(sql.substr(0, 8)) == "explain ") {
		sql = sql.substr(8);
	}
	const auto mode = setting(in.context, "dejaduck_mode");
	bool shared = !exact_only && mode == "shared";
	bool expanded_mode = shared || mode == "expanded";
	if (sql.size() > 2048 || sql.empty() ||
	    (!expanded_mode &&
	     (StringUtil::Lower(sql.substr(0, 7)) != "select " || sql.find_first_of("\"$?;") < sql.size() - 1))) {
		return;
	}
	if (expanded_mode && (sql.find_first_of("?$") != string::npos || sql.find(';') < sql.size() - 1)) {
		return;
	}
	Parser parser(in.context);
	parser.ParseQuery(sql);
	if (parser.statements.size() != 1 || parser.statements[0]->type != StatementType::SELECT_STATEMENT) {
		return;
	}
	auto &stmt = parser.statements[0]->Cast<SelectStatement>();
	if (stmt.node->type != QueryNodeType::SELECT_NODE) {
		return;
	}
	auto &s = stmt.node->Cast<SelectNode>();
	if (expanded_mode && !normalize_grouped(in.context, s, *table)) {
		return;
	}
	Tile t {};
	t.node = &s;
	t.expanded = expanded_mode;
	t.shared = shared;
	if (!read_tile(t, in.context) || !shape_ok(*root, g, t) || t.dims.size() > 3 || t.aggs.size() > 4) {
		return;
	}
	for (auto &m : s.modifiers) {
		if (m->type == ResultModifierType::ORDER_MODIFIER) {
			for (auto &o : m->Cast<OrderModifier>().orders) {
				if (col(*o.expression).empty()) {
					return;
				}
			}
		} else if (m->type == ResultModifierType::LIMIT_MODIFIER) {
			auto &l = m->Cast<LimitModifier>();
			if (l.offset || !l.limit || l.limit->GetExpressionClass() != EC::CONSTANT ||
			    l.limit_type != LimitValueType::ROW_COUNT) {
				return;
			}
		} else {
			return;
		}
	}
	auto db = cat.GetName().GetIdentifierName(), schema = table->ParentSchema().name.GetIdentifierName(),
	     tbl = table->name.GetIdentifierName();
	if (!simple(db) || !simple(schema) || !simple(tbl)) {
		return;
	}
	auto base = schema + "." + tbl;
	if (StringUtil::Lower(t.table) != StringUtil::Lower(base) ||
	    DatabaseManager::GetDefaultDatabase(in.context) != db) {
		return;
	}
	std::map<string, LogicalType> types;
	for (size_t i = 0; i < g.names.size(); i++) {
		types[StringUtil::Lower(g.names[i].GetIdentifierName())] = g.returned_types[i];
	}
	if (!t.date.empty() && types[StringUtil::Lower(t.date)] != LogicalType::DATE) {
		return;
	}
	if (!t.distinct_id.empty()) {
		EntryLookupInfo lookup(CatalogType::SCALAR_FUNCTION_ENTRY, QualifiedName(Identifier(t.edge)));
		auto entry = Catalog::GetEntry(in.context, lookup, OnEntryNotFound::RETURN_NULL);
		if (!entry || entry->type != CatalogType::AGGREGATE_FUNCTION_ENTRY ||
		    !entry->ParentCatalog().IsSystemCatalog()) {
			return;
		}
	}
	child_list_t<LogicalType> shape;
	Blocks fields;
	for (auto &dim : t.dims) {
		if (!simple(dim) || StringUtil::Lower(dim).find("__mq_") == 0) {
			return;
		}
		auto type = types[StringUtil::Lower(dim)];
		if (type.id() == LogicalTypeId::VARCHAR && !StringType::GetCollation(type).empty()) {
			return;
		}
		if (type != LogicalType::VARCHAR && type != LogicalType::BOOLEAN && type != LogicalType::DATE &&
		    type != LogicalType::INTEGER) {
			return;
		}
		if (!exact_only) {
			shape.emplace_back(Identifier(dim), type);
			fields.push_back(dim + " AS " + dim);
		}
	}
	std::map<string, string> states;
	for (auto &agg : t.aggs) {
		auto i = agg.find('(') + 1;
		auto column = agg.substr(i, agg.size() - i - 1);
		if (agg != "count(*)" && !simple(column)) {
			return;
		}
		auto type = agg == "count(*)" ? LogicalType(LogicalType::INTEGER) : types[StringUtil::Lower(column)];
		if (type != LogicalType::INTEGER && type != LogicalType::BIGINT) {
			return;
		}
		if (exact_only) {
			continue;
		}
		string a = "__mq_state_" + std::to_string(states.size());
		states[agg] = a;
		shape.emplace_back(Identifier(a), agg.rfind("count(", 0) == 0 ? LogicalType::BIGINT : LogicalType::HUGEINT);
		fields.push_back(agg + " AS " + a);
	}
	auto full = db + "." + base;
	auto tables = setting(in.context, "dejaduck_tables");
	if (tables.size() > 1024 || ("," + tables + ",").find("," + full + ",") == string::npos) {
		return;
	}
	if (!setting(in.context, "default_collation").empty() ||
	    BufferManager::GetBufferManager(in.context).GetMaxMemory() < 128ULL * 1024 * 1024) {
		return;
	}
	// optimize() already checked the row threshold on the small exact path.
	if (!exact_only) {
		uint64_t minimum = 0;
		if (!in.context.TryGetCurrentSetting(Identifier("dejaduck_min_rows"), minimum)) {
			return;
		}
		if (minimum > 0 && g.EstimateSourceCardinality(in.context) < minimum) {
			return;
		}
	}
	if (!canonical_functions(in.context)) {
		return;
	}
	string snap = "ducklake_current_snapshot('" + db + "')";
	auto version = exact_only ? SmallQuerySnapshot(in, db, cat.GetOid(), "SELECT * FROM " + snap)
	                          : snapshot(in, "SELECT * FROM " + snap);
	if (!version.IsValid()) {
		return;
	}
	Spec spec;
	spec.snapshot = version.GetIndex();
	if (!exact_only) {
		spec.row = LogicalType::STRUCT(std::move(shape));
	}
	spec.catalog = cat.GetOid();
	spec.connection = in.context.GetConnectionId();
	spec.database = db;
	spec.scope = scope;
	spec.lookup_only = explain;
	spec.tables = tables;
	spec.trace = setting(in.context, "dejaduck_trace") == "true";
	string source;
	if (!exact_only) {
		source = "SELECT " + join(fields) + " FROM " + full;
		if (!t.dims.empty()) {
			source += " GROUP BY " + join(Blocks(t.dims.begin(), t.dims.end()));
		}
	}
	auto prefix = KeyPart(scope) + KeyPart(tables) + KeyPart(std::to_string(table->oid)) +
	              KeyPart(std::to_string(cat.GetOid())) + KeyPart(std::to_string(spec.snapshot));
	if (scope == "session") {
		prefix += KeyPart(std::to_string(spec.connection));
	}
	auto &info = *static_cast<Info *>(in.info.get());
	spec.mode = mode;
	if (spec.mode != "grouped" && spec.mode != "exact" && spec.mode != "hybrid" && !expanded_mode && !exact_only) {
		return;
	}
	// A buyer meets a lower date bound iff their latest date meets the bound.
	// Count non-NULL ids by that date. Keep NULL-id rows so zero-count groups survive.
	// Upper bounds use the earliest date instead. Never mix sides or group keys.
	const auto settings = result_settings(in.context);
	string origin;
	if (shared) {
		origin = prefix + KeyPart(full) + KeyPart(settings);
		prefix = KeyPart("shared") + origin;
	}
	if (!t.distinct_id.empty()) {
		Blocks keys;
		for (auto &d : t.dims) {
			if (d != t.date) {
				keys.push_back(d);
			}
		}
		auto group = keys.empty() ? string() : join(keys) + ", ";
		// Match the order of the typed STRUCT built from t.dims above, even
		// when the date sorts before the other key. The inner group order
		// is independent of this projection.
		auto dims = join(Blocks(t.dims.begin(), t.dims.end()));
		source = "SELECT " + dims + ", count(__mq_id) AS __mq_state_0 FROM (SELECT " + group + t.distinct_id +
		         " AS __mq_id, " + t.edge + "(" + t.date + ") AS " + t.date + " FROM " + full + " GROUP BY " + group +
		         t.distinct_id + ") __mq_extreme GROUP BY " + group + t.date;
		if (!info.observed_other(prefix + KeyPart(source), s.where_clause->ToString(), explain)) {
			return;
		}
		spec.histogram = true;
	}
	root->ResolveOperatorTypes();
	Spec final = spec;
	Blocks names;
	string order, replacement;
	const bool eligible = spec.mode != "grouped" && final_shape(s, final, names, order, root->types);
	if (eligible) {
		final.exact = true;
		final.settings = settings;
		string types;
		for (auto &type : root->types) {
			types += KeyPart(type.ToString());
		}
		if (!acquire(in.context, info.exact, prefix + KeyPart(final.settings) + KeyPart(types) + KeyPart(sql), final)) {
			if (!explain) {
				return;
			}
			// A missing exact answer can still explain a completed grouped hit.
			final.exact = false;
			final.slot.reset();
		} else if (!final.owner) {
			replacement = "SELECT __mq_item.* FROM (SELECT unnest(dejaduck_final_read(ver)) AS __mq_item FROM " + snap +
			              " v(ver)) q" + order;
		}
	}
	if (replacement.empty()) {
		if (exact_only) {
			if (final.owner) {
				// Keep DuckDB's original plan on misses and observe only its final output.
				PlanCapture(in.context, std::make_shared<Spec>(final));
			}
			return;
		}
		if (spec.mode == "exact") {
			if (!final.exact) {
				return;
			}
			replacement = s.ToString();
		} else {
			string summary;
			if (shared && !spec.histogram && Settings::Get<LockConfigurationSetting>(in.context)) {
				const auto generation = setting(in.context, "dejaduck_generation");
				if (!generation.empty()) {
					if (eligible) {
						summary = PublishedInput(in.context, *table, t, states, final, generation);
					}
					// On a miss preserve the bound scan and its predicate pushdown.
					// The ordinary final-result observer can still handle this query.
					if (summary.empty()) {
						return;
					}
				}
			}
			if (summary.empty() && shared && !spec.histogram) {
				spec.slot = rollup(info.grouped, origin, t);
				if (spec.slot) {
					spec.rollup = true;
					spec.row = spec.slot->row_type;
				}
			}
			if (summary.empty() && !spec.slot &&
			    !acquire(in.context, spec.histogram ? info.ranges : info.grouped, prefix + KeyPart(source), spec)) {
				return;
			}
			bool producer = bool(spec.owner);
			if (producer && shared) {
				std::lock_guard<std::mutex> guard(spec.slot->mutex);
				if (spec.histogram) {
					spec.slot->max_bytes = 4ULL * 1024 * 1024;
				} else {
					spec.slot->origin = origin;
					spec.slot->dimensions = t.dims;
					spec.slot->columns = states;
					spec.slot->row_type = spec.row;
				}
			}
			string alias = "__mq_partial";
			Parser sub(in.context);
			sub.ParseQuery("SELECT * FROM " + alias);
			s.from_table = std::move(sub.statements[0]->Cast<SelectStatement>().node->Cast<SelectNode>().from_table);
			for (auto &pr : t.measures) {
				auto &field = s.select_list[pr.first];
				auto old = field->GetAlias();
				string expr = "sum(" + states[pr.second] + ")";
				if (pr.second.rfind("count(", 0) == 0) {
					expr = "CAST(coalesce(" + expr + ",0) AS BIGINT)";
				}
				auto &f = field->Cast<FunctionExpression>();
				if (name(f) == "/") {
					expr = "(" + expr + ") / " + arg(f, 1).ToString();
				}
				Parser ep(in.context);
				ep.ParseQuery("SELECT " + expr);
				field = std::move(ep.statements[0]->Cast<SelectStatement>().node->Cast<SelectNode>().select_list[0]);
				field->SetAlias(old);
			}
			string partial;
			if (!summary.empty()) {
				in.optimizer.binder.SetAlwaysRequireRebind();
				partial = std::move(summary);
			} else if (producer) {
				partial = "SELECT item.* FROM (SELECT r AS item, count(*) OVER () AS n FROM (" + source +
				          ") r) q CROSS JOIN " + snap + " v(ver) WHERE dejaduck_capture(item,n,ver)";
			} else {
				Blocks project;
				if (spec.rollup) {
					for (auto &dim : t.dims) {
						project.push_back("item." + dim + " AS " + dim);
					}
					for (auto &st : states) {
						project.push_back("item." + spec.slot->columns.at(st.first) + " AS " + st.second);
					}
				}
				partial = "SELECT " + (spec.rollup ? join(project) : string("item.*")) +
				          " FROM (SELECT unnest(dejaduck_read(ver)) AS item FROM " + snap + " v(ver))";
			}
			replacement = "WITH " + alias + " AS MATERIALIZED (" + partial + ") " + s.ToString();
		}
		if (final.owner) {
			// Observe the final typed rows only after aggregation and LIMIT.
			// A saturated LIMIT, abandoned execution or overflow cannot become a hit.
			replacement = "SELECT __mq_item.* FROM (SELECT __mq_result AS __mq_item, count(*) OVER () AS "
			              "__mq_n FROM (" +
			              replacement + ") __mq_result(" + join(names) + ")) __mq_q CROSS JOIN " + snap +
			              " __mq_version(__mq_v) WHERE dejaduck_final_capture(__mq_item,__mq_n,__mq_v)" + order;
		}
	}
	Parser compiled(in.context);
	compiled.ParseQuery(replacement);
	auto binder = Binder::CreateBinder(in.context, &in.optimizer.binder);
	struct Guard {
		~Guard() {
			Targets().grouped = nullptr;
			Targets().final = nullptr;
		}
	} guard;
	Targets().grouped = spec.slot ? &spec : nullptr;
	Targets().final = final.exact ? &final : nullptr;
	auto bound = binder->Bind(*compiled.statements[0]);
	if (root->types == bound.types) {
		root = std::move(bound.plan);
	}
}
// Per-connection admission hints only. A fingerprint can never select an
// answer. A collision just sends a query through the normal eligibility checks.
struct RecentStatements : ClientContextState {
	std::array<size_t, 128> fingerprints {};
	idx_t count = 0;
	idx_t next = 0;
	bool Seen(const string &sql) {
		const auto fingerprint = std::hash<string> {}(sql);
		for (idx_t i = 0; i < count; i++) {
			if (fingerprints[i] == fingerprint) {
				return true;
			}
		}
		fingerprints[next] = fingerprint;
		next = (next + 1) % fingerprints.size();
		if (count < fingerprints.size()) {
			count++;
		}
		return false;
	}
};
static bool AdmitSessionQuery(ClientContext &ctx) {
	bool adaptive = false;
	if (!ctx.TryGetCurrentSetting(Identifier("dejaduck_adaptive"), adaptive) || !adaptive) {
		return true;
	}
	const auto &sql = ctx.GetCurrentQuery();
	if (sql.empty() || sql.size() > 2048 || StringUtil::Lower(sql.substr(0, 7)) != "select ") {
		return false;
	}
	auto history = ctx.registered_state->GetOrCreate<RecentStatements>("dejaduck.admission.v1");
	if (history->Seen(sql)) {
		return true;
	}
	if (setting(ctx, "dejaduck_trace") == "true") {
		fprintf(stderr, "DEJADUCK deferred\n");
	}
	return false;
}
// Both rewrite paths require a bound aggregate and a DuckLake scan. DuckLake
// also plans catalog queries on the way to a scan. Reject those and ordinary
// projections before reparsing SQL or asking a source for cardinality.
// A positive result is only a hint. The full admission checks still run.
static bool MayReuse(LogicalOperator &root) {
	bool aggregate = false;
	bool lake = false;
	vector<LogicalOperator *> pending;
	auto op = &root;
	for (;;) {
		if (op->type == LogicalOperatorType::LOGICAL_AGGREGATE_AND_GROUP_BY) {
			aggregate = true;
		} else if (op->type == LogicalOperatorType::LOGICAL_GET) {
			if (op->Cast<LogicalGet>().GetName() != "DUCKLAKE_SCAN") {
				return false;
			}
			lake = true;
		}
		if (aggregate && lake) {
			return true;
		}
		if (!op->children.empty()) {
			for (idx_t i = 1; i < op->children.size(); ++i) {
				pending.push_back(op->children[i].get());
			}
			op = op->children[0].get();
		} else if (!pending.empty()) {
			op = pending.back();
			pending.pop_back();
		} else {
			return false;
		}
	}
}
static void optimize(OptimizerExtensionInput &in, unique_ptr<LogicalOperator> &root) {
	try {
		if (!root || Targets().grouped || Targets().final || in.context.GetConnectionType() != ConnectionType::USER) {
			return;
		}
		if (!MayReuse(*root)) {
			return;
		}
		const auto scope = setting(in.context, "dejaduck_scope");
		if (scope != "session" && scope != "trusted_instance") {
			return;
		}
		// Avoid parsing small scans twice. Only single-source plans qualify for this shortcut.
		auto leaf = root.get();
		while (leaf->children.size() == 1) {
			leaf = leaf->children[0].get();
		}
		if (leaf->type == LogicalOperatorType::LOGICAL_GET) {
			auto &scan = leaf->Cast<LogicalGet>();
			uint64_t minimum = 0;
			if (scan.GetName() != "DUCKLAKE_SCAN" ||
			    !in.context.TryGetCurrentSetting(Identifier("dejaduck_min_rows"), minimum)) {
				return;
			}
			if (minimum > 0) {
				const auto rows = scan.EstimateSourceCardinality(in.context);
				if (rows < minimum) {
					return;
				}
				if (rows < 100000 && setting(in.context, "dejaduck_mode") == "shared") {
					// Avoid building grouped intermediates for small approved sources.
					// Trusted peers can reuse an answer before this connection repeats.
					if (scope != "session" || AdmitSessionQuery(in.context)) {
						rewrite(in, root, true);
					}
					return;
				}
			}
		}
		if (root && root->type == LogicalOperatorType::LOGICAL_EXPLAIN && root->children.size() == 1) {
			rewrite(in, root->children[0], false, true);
		} else {
			auto original = root.get();
			if (root->type == LogicalOperatorType::LOGICAL_LIMIT && setting(in.context, "dejaduck_mode") == "shared" &&
			    MatchRankedCount(*root).limit) {
				expanded(in, root);
				return;
			}
			rewrite(in, root);
			if (original == root.get() && (setting(in.context, "dejaduck_mode") == "expanded" ||
			                               setting(in.context, "dejaduck_mode") == "shared")) {
				expanded(in, root);
			}
		}
	} catch (const IOException &) {
		// The lookup is optional. Keep the untouched plan and let the actual scan
		// report any underlying access failure. Interrupts and internal errors propagate.
		return;
	} catch (const BinderException &) {
		return;
	} catch (const ParserException &) {
		return;
	} catch (const CatalogException &) {
		return;
	}
}
} // namespace duo
extern "C" {
DUCKDB_CPP_EXTENSION_ENTRY(dejaduck, loader) {
	auto &config = DBConfig::GetConfig(loader.GetDatabaseInstance());
	config.AddExtensionOption("dejaduck_mode", "grouped, exact, hybrid, expanded or shared", LogicalType::VARCHAR,
	                          Value("grouped"));
	config.AddExtensionOption("dejaduck_scope", "off, session or trusted_instance", LogicalType::VARCHAR, Value("off"));
	config.AddExtensionOption("dejaduck_tables", "Approved low-cardinality sources", LogicalType::VARCHAR, Value(""));
	config.AddExtensionOption("dejaduck_generation", "Trusted DuckLake summary publication for locked shared mode",
	                          LogicalType::VARCHAR, Value(""));
	config.AddExtensionOption("dejaduck_min_rows", "Skip small estimated source scans", LogicalType::UBIGINT,
	                          Value::UBIGINT(10000));
	config.AddExtensionOption("dejaduck_adaptive", "Defer small session captures until repeated SQL",
	                          LogicalType::BOOLEAN, Value::BOOLEAN(false));
	config.AddExtensionOption("dejaduck_trace", "Emit cache event names", LogicalType::BOOLEAN, Value::BOOLEAN(false));
	ScalarFunction read("dejaduck_read", vector<LogicalType> {LogicalType::UBIGINT}, LogicalType::ANY, duo::read_state,
	                    duo::bind_read);
	ScalarFunction observe("dejaduck_capture",
	                       vector<LogicalType> {LogicalType::ANY, LogicalType::BIGINT, LogicalType::UBIGINT},
	                       LogicalType::BOOLEAN, duo::capture, duo::bind_capture);
	read.SetVolatile();
	observe.SetVolatile();
	loader.RegisterFunction(read);
	loader.RegisterFunction(observe);
	ScalarFunction final_read("dejaduck_final_read", vector<LogicalType> {LogicalType::UBIGINT}, LogicalType::ANY,
	                          duo::read_state, duo::bind_final_read);
	ScalarFunction final_observe("dejaduck_final_capture",
	                             vector<LogicalType> {LogicalType::ANY, LogicalType::BIGINT, LogicalType::UBIGINT},
	                             LogicalType::BOOLEAN, duo::capture, duo::bind_final_capture);
	final_read.SetVolatile();
	final_observe.SetVolatile();
	loader.RegisterFunction(final_read);
	loader.RegisterFunction(final_observe);
	OptimizerExtension ext;
	ext.pre_optimize_function = duo::optimize;
	ext.optimize_function = duo::post_capture;
	ext.optimizer_info = make_shared_ptr<duo::Info>();
	OptimizerExtension::Register(config, std::move(ext));
}
}
} // namespace duckdb
