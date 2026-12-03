"""L2 按五字段、确认状态、有效期和版本链筛选规则。"""

from .intake import rule_key

FIELDS = ("employeeCode", "customerId", "region", "effectiveDate", "ruleVersion")


def field_states(record):
    """入参为一条原始单据，返回五字段状态，非法结构时抛出。"""
    states = {}
    for field in FIELDS:
        if field in record["unconfirmed"]:
            states[field] = "unconfirmed"  # 即使有暂填值，也不能当作已确认参与关联。
        else:
            states[field] = "missing" if record[field] is None else "confirmed"
    return states


def valid_chain(rule, versions):
    """入参为目标版本及索引，返回链是否存在且有序，断链或循环时返回 False。"""
    seen = set()
    while rule["previousVersion"]:
        key = rule_key(rule)
        previous = versions.get((*key[:2], rule["previousVersion"]))
        if key in seen or not previous or previous["effectiveFrom"] > rule["effectiveFrom"]:
            return False
        seen.add(key)
        rule = previous
    return True


def version_candidates(rules, customer, region, as_of):
    """入参为规则、客户地区与 ISO 日期，返回时间有效候选和版本索引。"""
    source = [rule for rule in rules if (rule["customerId"], rule["region"]) == (customer, region)]
    versions = {rule_key(rule): rule for rule in source}
    candidates = [
        rule for rule in source if rule["state"] == "confirmed" and rule["effectiveFrom"] <= as_of
        and (not rule["effectiveTo"] or as_of <= rule["effectiveTo"])
    ]
    return candidates, versions
