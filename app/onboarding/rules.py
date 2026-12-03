"""L3 确定性质量检查与缺项候选，保留原行证据。"""

import unicodedata
from collections import Counter, defaultdict
from datetime import datetime

from .versioning import FIELDS, field_states, valid_chain, version_candidates


def normalize(value):
    """入参为业务材料名，返回 NFKC 归一化名称，非字符串时抛出。"""
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


def record_index(records):
    """入参为原始单据，返回编号次数与已明确关联组，没有关联号的单据保持独立。"""
    counts = Counter(record["recordId"] for record in records)
    groups = defaultdict(list)
    for row, record in enumerate(records, 1):
        if record["linkId"]:
            groups[record["linkId"]].append((row, record))
    return counts, groups


def issue(code, message, source=None, **details):
    """入参为错误码、说明、来源与附加字段，返回待人工复核条目。"""
    return {"code": code, "message": message, "source": source, **details}


def check(snapshot, row, index):
    """入参为快照、原行号与关联索引，返回确定性结果、未识别材料和可用规则。"""
    record = snapshot["records"][row - 1]
    counts, groups = index
    linked = groups[record["linkId"]] if record["linkId"] else [(row, record)]
    states = field_states(record)
    result = {"row": row, "recordId": record["recordId"], "linkId": record["linkId"], "source": record["source"],
              "fields": states, "ruleVersion": record["ruleVersion"], "businessAt": record["businessAt"],
              "receivedAt": snapshot["receivedAt"], "missingItems": [], "modelCandidates": [],
              "openQuestions": [], "status": "candidate"}
    questions = result["openQuestions"]
    if not record["linkId"]:
        questions.append(issue("UNLINKED_RECORD", "缺少统一关联号，请人工关联", record["source"]))
    for related_row, related in linked:
        if counts[related["recordId"]] > 1:
            questions.append(issue("DUPLICATE_RECORD", "原始单据编号重复", related["source"], row=related_row))
        if not related["businessAt"]:
            questions.append(issue("MISSING_BUSINESS_TIME", "业务发生时间缺失，不能使用回填时间", related["source"],
                                   row=related_row))
        elif datetime.fromisoformat(related["businessAt"]) > datetime.fromisoformat(snapshot["exportedAt"]):
            questions.append(issue("INVALID_BUSINESS_TIME", "业务发生时间晚于导出时间", related["source"],
                                   row=related_row))
        for field, state in field_states(related).items():
            if state != "confirmed":
                questions.append(issue("FIELD_" + state.upper(), "关键字段需要人工核实", related["source"],
                                       row=related_row, field=field))
        if any(related[field] != record[field] for field in FIELDS):
            questions.append(issue("LINK_CONFLICT", "关联号相同但关键字段不一致", related["source"], row=related_row))
    if questions:
        return result, [], None
    candidates, versions = version_candidates(snapshot["rules"], record["customerId"], record["region"],
                                               record["effectiveDate"])
    result["versionCandidates"] = [rule["version"] for rule in candidates]
    indicated = versions.get((record["customerId"], record["region"], record["ruleVersion"]))
    if not indicated or not valid_chain(indicated, versions):
        questions.append(issue("BROKEN_VERSION_CHAIN", "声明的规则版本不存在或版本链断裂", record["source"]))
    elif len(candidates) != 1 or candidates[0]["version"] != indicated["version"]:
        questions.append(issue("VERSION_UNCONFIRMED", "有效版本不唯一或声明版本无法确认", record["source"]))
    if questions:
        return result, [], None
    rule = indicated
    by_id = {item["itemId"]: item for item in rule["items"]}
    names = defaultdict(set)
    for item in rule["items"]:
        for alias in (item["name"], *item["aliases"]):
            names[normalize(alias)].add(item["itemId"])
    received = set()
    unmatched = []
    for related_row, related in linked:
        for material in related["materials"]:
            match = {material["itemId"]} if material["itemId"] else names[normalize(material["name"])]
            if len(match) != 1 or not match.issubset(by_id):
                unmatched.append(material)
                continue
            item_id = next(iter(match))
            if material["unit"] != by_id[item_id]["unit"]:
                questions.append(issue("UNIT_MISMATCH", "材料计量单位与规则不同", material["source"], row=related_row,
                                       itemId=item_id, ruleSource=by_id[item_id]["source"]))
            else:
                received.add(item_id)
    if not questions:
        for item in rule["items"]:
            if item["required"] and item["itemId"] not in received and not unmatched:
                result["missingItems"].append({"itemId": item["itemId"], "name": item["name"],
                                               "source": item["source"], "reviewNode": "items"})
    for material in unmatched:
        questions.append(issue("MATERIAL_UNCONFIRMED", "材料名称待确认，无法安全判断剩余缺项", material["source"]))
    return result, unmatched, rule
