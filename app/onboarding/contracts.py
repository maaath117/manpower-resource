"""接口数据契约，仅允许脱敏字段和白名单状态。"""

import re
import unicodedata
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

PERSONAL_PATTERN = re.compile(r"(?<!\d)(?:\d{17}[\dXx]|[1-9]\d{14}|1[3-9]\d{9}|\d{16,19})(?!\d)|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")  # 拦截常见原始敏感字段形态。


def safe_text(value):
    """入参为具备长度限制的文本，返回清理后的文本，发现常见个人字段或隐形控制符时拒绝。"""
    normalized = unicodedata.normalize("NFKC", value)
    compact = re.sub(r"[\s()\-]+", "", normalized)
    # 仅作辅助拦截，源头脱敏仍以导出方的白名单与确认流程为准。
    if PERSONAL_PATTERN.search(normalized) or PERSONAL_PATTERN.search(compact) or any(
        unicodedata.category(char).startswith("C") and char not in "\n\t\r" for char in normalized
    ):
        raise ValueError("内容含敏感格式或控制字符")
    return value


Code = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"), AfterValidator(safe_text)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100), AfterValidator(safe_text)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400), AfterValidator(safe_text)]
Role = Literal["L1", "L2", "L3", "L4", "L5", "L6"]


class Payload(BaseModel):
    """公共载荷基类，拒绝未知字段，防止原始个人字段被额外写入。"""

    model_config = ConfigDict(extra="forbid")


class Source(Payload):
    """来源包含材料编号、名称、原始位置和项次。"""

    documentId: Code
    document: Label
    location: Label
    itemNo: Annotated[int, Field(strict=True, ge=1, le=10000)]


class RuleItem(Payload):
    """已整理的单条规则及原文引用。"""

    itemId: Code
    name: Label
    aliases: list[Label] = Field(default_factory=list, max_length=20)
    required: bool = Field(strict=True)
    unit: Code
    excerpt: Text
    source: Source


class Rule(Payload):
    """客户与服务地区限定的规则版本，结束日期包含当日。"""

    customerId: Code
    region: Code
    version: Code
    previousVersion: Code | None = None
    effectiveFrom: date
    effectiveTo: date | None = None
    state: Literal["confirmed", "unconfirmed", "void"]
    voidReason: Text | None = None
    items: list[RuleItem] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def consistent(self):
        """入参为已解析版本，返回版本自身，发现无效日期或作废缺原因时拒绝。"""
        if self.effectiveTo and self.effectiveFrom > self.effectiveTo:
            raise ValueError("规则有效期无效")
        if (self.state == "void") != bool(self.voidReason):
            raise ValueError("只有作废版本必须填写作废原因")
        if len({item.itemId for item in self.items}) != len(self.items):
            raise ValueError("同一规则版本的材料编号重复")
        return self


class Material(Payload):
    """只读导出中的材料名称、单位及原始位置。"""

    itemId: Code | None = None
    name: Label
    unit: Code
    source: Source


class Record(Payload):
    """单张原始单据，null 表缺失，unconfirmed 显式记录尚未核实。"""

    recordId: Code
    linkId: Code | None = None
    employeeCode: Code | None = None
    customerId: Code | None = None
    region: Code | None = None
    effectiveDate: date | None = None
    ruleVersion: Code | None = None
    unconfirmed: list[Literal["employeeCode", "customerId", "region", "effectiveDate", "ruleVersion"]] = Field(default_factory=list, max_length=5)
    businessAt: AwareDatetime | None = None
    backfilledAt: AwareDatetime | None = None
    source: Source
    materials: list[Material] = Field(default_factory=list, max_length=100)


class Export(Payload):
    """脱敏只读导出的一个完整批次，接收时间由服务器生成。"""

    deidentified: Literal[True]
    batchId: Code
    sourceRevision: Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]
    exportedAt: AwareDatetime
    rules: list[Rule] = Field(max_length=500)
    records: list[Record] = Field(min_length=1, max_length=1000)


class ChecklistRequest(Payload):
    """按快照原行位置核对，重复编号仍可定位原行。"""

    snapshotId: Code | None = None
    rows: list[Annotated[int, Field(strict=True, ge=1, le=1000)]] = Field(min_length=1, max_length=50)
    useModel: bool = Field(default=True, strict=True)


Node = Literal["version", "ownership", "items", "formal", "queue", "external"]


class ReviewRequest(Payload):
    """人工动作绑定清单及乐观锁版本，保留经手人与交接信息。"""

    checklistId: Code
    revision: Annotated[int, Field(strict=True, ge=0)]
    node: Node
    decision: Literal["accepted", "rejected", "unconfirmed"]
    reason: Text
    recipient: Code
    pending: Text
    dueAt: AwareDatetime


class CreateTenant(Payload):
    """租户管理只收组织编号及显示名。"""

    id: Code
    name: Label


class CreateUser(Payload):
    """租户成员账号为业务代号，身份与角色由管理端分配。"""

    tenantId: Code
    userId: Code
    role: Role


class CreateProject(Payload):
    """项目属于一个租户，使用稳定标识。"""

    tenantId: Code
    id: Code
    name: Label


class AskRequest(Payload):
    """Wiki 提问仅用于检索脱敏规则，需明确客户、地区和业务日期。"""

    customerId: Code
    region: Code
    asOf: date
    question: Text
