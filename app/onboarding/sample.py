"""本地演示与验收使用的 50 单合成只读导出。"""

from datetime import timedelta

from .audit import utcnow


def source(item_no, *, material=False):
    """入参为行号及规则来源标志，返回合成原文定位。"""
    if material:
        return {"documentId": "DEMO-RULEBOOK", "document": "演练入职材料规范", "location": "第 2 页 · 材料清单",
                "itemNo": item_no}
    return {"documentId": "DEMO-EXPORT", "document": "演练原始服务单导出", "location": f"原表第 {item_no} 行",
            "itemNo": item_no}


def build_sample():
    """无入参，返回含 45 条可判定和 5 条异常样例的当前合成批次。"""
    now = utcnow()
    date = now.date().isoformat()
    items = [
        {"itemId": "INFO-FORM", "name": "员工信息登记表", "aliases": ["入职登记表"], "required": True,
         "unit": "sheet", "excerpt": "每笔演练服务单须附一份员工信息登记表。", "source": source(1, material=True)},
        {"itemId": "SERVICE-ACK", "name": "服务确认回执", "aliases": ["确认回执"], "required": True,
         "unit": "copy", "excerpt": "服务确认回执需要一份，原表材料项次为第 2 项。", "source": source(2, material=True)},
        {"itemId": "REGION-LIST", "name": "区域材料清单", "aliases": ["地区清单"], "required": True,
         "unit": "copy", "excerpt": "本地区须提供一份区域材料清单，使用当前服务地区版本。", "source": source(3, material=True)},
    ]
    baseline = {"customerId": "DEMO-C1", "region": "CN-SH", "version": "SH-V1", "effectiveFrom": date,
                "state": "confirmed", "items": items}
    records = []
    for row in range(1, 51):
        present = [item for index, item in enumerate(items) if index != (row - 1) % 3]
        records.append({"recordId": f"REC-{row:03d}", "linkId": f"LINK-{row:03d}", "employeeCode": f"SIM-{row:03d}",
                        "customerId": "DEMO-C1", "region": "CN-SH", "effectiveDate": date, "ruleVersion": "SH-V1",
                        "businessAt": (now - timedelta(minutes=30)).isoformat(),
                        "backfilledAt": (now - timedelta(minutes=5)).isoformat(), "source": source(row),
                        "materials": [{"itemId": item["itemId"], "name": item["name"], "unit": item["unit"],
                                       "source": source(row)} for item in present]})
    records[45]["linkId"] = None
    records[45]["employeeCode"] = None
    records[45]["unconfirmed"] = ["customerId"]
    records[46]["businessAt"] = None
    records[47]["ruleVersion"] = "SH-V2"
    records[48]["materials"][0]["unit"] = "box"
    records[49]["recordId"] = records[46]["recordId"]
    # 使用已确认别名验证可复现的规则匹配。
    records[44]["materials"][0]["itemId"] = None
    records[44]["materials"][0]["name"] = items[0]["aliases"][0]
    return {"deidentified": True, "batchId": "DEMO-BATCH", "sourceRevision": 1, "exportedAt": now.isoformat(),
            "rules": [baseline, {**baseline, "version": "SH-V2", "previousVersion": "SH-MISSING",
                                  "effectiveFrom": (now.date() + timedelta(days=1)).isoformat()}],
            "records": records}
