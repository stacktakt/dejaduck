// Called after the shared matcher has verified the bound base table, aggregates,
// read transaction, settings and source allowlist. A host with a locked config
// opts in to one trusted, immutable publication. See docs/summaries.md.
static bool PublishedLimit(const TableCatalogEntry &table, const Tile &tile, size_t limit) {
	auto &columns = table.GetColumns();
	auto ncols = columns.LogicalColumnCount();
	if (!ncols) {
		return false;
	}
	auto &marker = columns.GetColumn(LogicalIndex(ncols - 1));
	const string prefix = "__dd_rows_";
	auto field = marker.GetName().GetIdentifierName();
	if (marker.Type() != LogicalType::BOOLEAN || !StringUtil::StartsWith(field, prefix)) {
		return false;
	}
	auto digits = field.substr(prefix.size());
	if (digits.empty() || digits.size() > 9 || digits.find_first_not_of("0123456789") != string::npos) {
		return false;
	}
	// Filtering or rolling up a summary can only reduce its group count.
	// A truncated, unordered LIMIT could otherwise select different groups.
	const auto &keys = tile.node->groups.group_expressions;
	if (keys.empty() || std::stoul(digits) <= limit) {
		return true;
	}
	bool limited = false;
	for (const auto &modifier : tile.node->modifiers) {
		if (modifier->type == ResultModifierType::LIMIT_MODIFIER) {
			limited = true;
		}
		if (keys.size() == 1 && modifier->type == ResultModifierType::ORDER_MODIFIER) {
			// Sorting by the only grouping key gives a total order.
			auto &terms = modifier->Cast<OrderModifier>().orders;
			auto &first = *tile.node->select_list.front();
			if (terms.size() == 1 && first.HasAlias() && first.ToString() == keys[0]->ToString() &&
			    StringUtil::CIEquals(col(*terms[0].expression), first.GetAlias().GetIdentifierName())) {
				return true;
			}
		}
	}
	return !limited;
}

static string PublishedInput(ClientContext &ctx, TableCatalogEntry &source, const Tile &tile,
                             const std::map<string, string> &states, const Spec &spec, const string &generation) {
	const auto prefix = std::to_string(spec.snapshot) + "_";
	if (generation.size() != prefix.size() + 32 || !StringUtil::StartsWith(generation, prefix) ||
	    generation.find_first_not_of("0123456789abcdef", prefix.size()) != string::npos || !tile.date.empty() ||
	    !tile.distinct_id.empty()) {
		return "";
	}
	if (tile.filtered) {
		auto &predicate = *tile.node->where_clause;
		if (predicate.GetExpressionClass() != EC::COMPARISON ||
		    predicate.GetExpressionType() != ExpressionType::COMPARE_EQUAL ||
		    source.GetColumn(Identifier(col(predicate.Cast<ComparisonExpression>().Left()))).Type() !=
		        LogicalType::BOOLEAN) {
			return "";
		}
	}
	auto &catalog = source.ParentCatalog();
	auto &schema = source.ParentSchema().name;
	// The trusted publisher orders summaries by preference. Do not enumerate
	// tables or bind a view to discover potential matches.
	for (idx_t slot = 0; slot < 4; slot++) {
		Identifier name("__dejaduck_v1_" + generation + "_" + std::to_string(slot) + "_" +
		                source.name.GetIdentifierName());
		auto entry = catalog.GetEntry(ctx, CatalogType::TABLE_ENTRY, schema, name, OnEntryNotFound::RETURN_NULL);
		if (!entry || entry->type != CatalogType::TABLE_ENTRY || entry->temporary ||
		    &entry->ParentCatalog() != &catalog) {
			continue;
		}
		auto &table = entry->Cast<TableCatalogEntry>();
		if (!PublishedLimit(table, tile, spec.limit)) {
			continue;
		}
		Blocks fields;
		for (auto &dim : tile.dims) {
			Identifier key("d_" + dim);
			if (table.ColumnExists(key) && table.GetColumn(key).Type() == source.GetColumn(Identifier(dim)).Type()) {
				fields.push_back("d_" + dim + " AS " + dim);
			}
		}
		for (auto &measure : states) {
			const auto &agg = measure.first;
			const auto pos = agg.find('(');
			auto field =
			    agg == "count(*)" ? "n_all" : agg.substr(0, pos) + "_" + agg.substr(pos + 1, agg.size() - pos - 2);
			bool sum = agg.rfind("sum(", 0) == 0;
			Identifier key(field);
			// Parquet may store HUGEINT as DOUBLE. Accept only exact fixed-point sums.
			if (table.ColumnExists(key) &&
			    table.GetColumn(key).Type() == (sum ? LogicalType::DECIMAL(38, 0) : LogicalType::BIGINT)) {
				fields.push_back(field + (sum ? "::HUGEINT AS " : " AS ") + measure.second);
			}
		}
		if (fields.size() == states.size() + tile.dims.size()) {
			return "SELECT " + join(fields) + " FROM " + QualifiedName(catalog.GetName(), schema, name).ToString();
		}
	}
	return "";
}
