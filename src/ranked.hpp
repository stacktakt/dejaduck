// A constant GROUP BY key cannot split a nonempty group. A ranked count can
// therefore supply a second query which prepends a constant label. Match the
// bound plan (including column IDs), never tokens or rendered SQL fragments.
struct RankedCount {
	idx_t limit = 0;
	string label;
	string key;
};

static bool RefersTo(const Expression &expr, TableIndex table, idx_t column) {
	if (expr.GetExpressionClass() != EC::BOUND_COLUMN_REF) {
		return false;
	}
	auto &ref = expr.Cast<BoundColumnRefExpression>();
	return !ref.Depth() && ref.Binding().table_index == table && ref.Binding().column_index.GetIndex() == column;
}

static RankedCount MatchRankedCount(LogicalOperator &root) {
	using L = LogicalOperatorType;
	auto op = &root;
	for (auto kind :
	     {L::LOGICAL_LIMIT, L::LOGICAL_ORDER_BY, L::LOGICAL_PROJECTION, L::LOGICAL_AGGREGATE_AND_GROUP_BY}) {
		if (op->type != kind || op->children.size() != 1) {
			return {};
		}
		op = op->children[0].get();
	}
	if (op->type != L::LOGICAL_GET) {
		return {};
	}
	auto &scan = op->Cast<LogicalGet>();
	auto &limit = root.Cast<LogicalLimit>();
	auto &order = root.children[0]->Cast<LogicalOrder>();
	auto &projection = order.children[0]->Cast<LogicalProjection>();
	auto &agg = projection.children[0]->Cast<LogicalAggregate>();
	auto width = projection.expressions.size();
	if ((width != 2 && width != 3) || limit.limit_val.Type() != LimitNodeType::CONSTANT_VALUE ||
	    limit.offset_val.Type() != LimitNodeType::UNSET || order.orders.size() != 1 ||
	    order.orders[0].type != OrderType::DESCENDING ||
	    !RefersTo(*order.orders[0].expression, projection.table_index, width - 1) || agg.groups.size() != width - 1 ||
	    agg.expressions.size() != 1 || !agg.grouping_functions.empty() || agg.grouping_sets.size() > 1 ||
	    (!agg.grouping_sets.empty() && agg.grouping_sets[0].size() != agg.groups.size()) ||
	    !RefersTo(*projection.expressions.back(), agg.aggregate_index, 0) ||
	    agg.expressions[0]->GetExpressionClass() != EC::BOUND_AGGREGATE) {
		return {};
	}
	const auto k = limit.limit_val.GetConstantValue();
	auto &count = agg.expressions[0]->Cast<BoundAggregateExpression>();
	if (k == 0 || k >= EXACT_ROWS || !count.GetChildren().empty() || count.GetFilter() || count.IsDistinct() ||
	    count.GetOrderBys() || count.Function().GetName().GetIdentifierName() != "count_star") {
		return {};
	}
	string label;
	if (width == 3) {
		if (!RefersTo(*projection.expressions[0], agg.group_index, 0) ||
		    agg.groups[0]->GetExpressionClass() != EC::BOUND_CONSTANT) {
			return {};
		}
		auto &value = agg.groups[0]->Cast<BoundConstantExpression>().GetValue();
		if (value.type() != LogicalType::INTEGER || value.IsNull() || value.GetValue<int32_t>() < 0) {
			return {};
		}
		label = std::to_string(value.GetValue<int32_t>());
	}
	if (!RefersTo(*projection.expressions[width - 2], agg.group_index, width - 2) ||
	    agg.groups.back()->GetExpressionClass() != EC::BOUND_COLUMN_REF) {
		return {};
	}
	auto &group = agg.groups.back()->Cast<BoundColumnRefExpression>();
	auto col_index = group.Binding().column_index.GetIndex();
	if (group.Depth() || group.Binding().table_index != scan.table_index || col_index >= scan.GetColumnIds().size()) {
		return {};
	}
	auto &id = scan.GetColumnIds()[col_index];
	if (!id.HasPrimaryIndex() || id.GetPrimaryIndex() >= scan.names.size() || id.HasChildren()) {
		return {};
	}
	return {k, label, std::to_string(id.GetPrimaryIndex()) + "|" + std::to_string(k)};
}
