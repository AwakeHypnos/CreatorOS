"""纵向 MVP 的确定性应用服务。"""

import hashlib
import re
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from creatoros.application.ports import LLMPort, PlatformConnector
from creatoros.domain.models import DataSourceType, PublicationState
from creatoros.infrastructure.repository import SQLAlchemyRepository


class GeneratedVariant(BaseModel):
    """校验单个平台内容变体的输出结构。"""

    title: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)


class GeneratedContent(BaseModel):
    """校验内容生成节点必须返回的完整结构。"""

    topic: str = Field(min_length=1, max_length=300)
    canonical_text: str = Field(min_length=1)
    fact_list: list[str]
    variants: dict[str, GeneratedVariant]


PLATFORMS = ("douyin", "xiaohongshu", "kuaishou", "wechat_official")


class RiskService:
    """使用确定性规则拦截缺少证据支撑的数值结论。"""

    numeric_pattern = re.compile(r"\d+(?:\.\d+)?%?")

    def review(self, text: str, evidence_contents: list[str]) -> dict[str, Any]:
        """检查正文中的数值是否能在已导入证据中找到。"""

        values = set(self.numeric_pattern.findall(text))
        corpus = "\n".join(evidence_contents)
        unsupported = sorted(value for value in values if value not in corpus)
        items = [
            {
                "code": "UNSUPPORTED_NUMBER",
                "severity": "high",
                "message": f"数值 {value} 缺少证据支持",
            }
            for value in unsupported
        ]
        return {"status": "blocked" if items else "passed", "items": items}


class VerticalMVPService:
    """编排画像、证据、确定性评分、内容生成和风险审核。"""

    def __init__(
        self,
        repository: SQLAlchemyRepository,
        llm: LLMPort,
        risk_service: RiskService | None = None,
    ) -> None:
        """注入存储和模型端口，保证工作流可替换、可测试。"""

        self.repository = repository
        self.llm = llm
        self.risk_service = risk_service or RiskService()

    async def run(self) -> dict[str, Any]:
        """执行首个纵向工作流并保存 Run 与内容聚合。"""

        profile = self.repository.get_profile()
        evidence = self.repository.list_evidence()
        if profile is None:
            raise ValueError("请先填写创作者画像")
        if not evidence:
            raise ValueError("证据不足：请先导入至少一条带来源和观测时间的证据")

        evidence_payload = [self._serialize_evidence(item) for item in evidence]
        niche_candidates = self._score_niches(
            profile.skills, profile.resources, profile.weekly_hours
        )
        context = {
            "profile": {
                "goals": profile.goals,
                "skills": profile.skills,
                "resources": profile.resources,
                "audience": profile.audience,
                "weekly_hours": profile.weekly_hours,
            },
            "niche_candidates": niche_candidates,
            "evidence": evidence_payload,
        }
        run = self.repository.create_ai_run(
            provider=self.llm.name,
            input_json=context,
            evidence_ids=[item.id for item in evidence],
        )
        try:
            generation = await self.llm.generate_content(context)
            generated = GeneratedContent.model_validate(generation.content)
            missing_platforms = sorted(set(PLATFORMS) - set(generated.variants))
            if missing_platforms:
                raise ValueError(f"模型缺少平台变体：{', '.join(missing_platforms)}")
            risk = self.risk_service.review(
                generated.canonical_text,
                [item.content for item in evidence],
            )
            content = self.repository.create_content_bundle(
                topic=generated.topic,
                canonical_text=generated.canonical_text,
                fact_list=generated.fact_list,
                variants={key: value.model_dump() for key, value in generated.variants.items()},
                risk_status=risk["status"],
                risk_items=risk["items"],
            )
            contract = {
                "conclusion": f"建议围绕“{generated.topic}”完成一轮多平台验证",
                "evidence_ids": [item.id for item in evidence],
                "confidence": "medium",
                "assumptions": ["用户导入的证据可用于本次内容策划"],
                "limitations": ["当前样本不足以判断内容效果因果"],
                "recommended_actions": ["审核四个平台变体并选择发布方式"],
            }
            output = {
                "niche_candidates": niche_candidates,
                "content_item_id": content.id,
                "risk_review": risk,
                "evidence_contract": contract,
            }
            self.repository.complete_ai_run(run.id, output, generation.usage.cost_usd)
            return {"run_id": run.id, **output}
        except (ValidationError, ValueError, KeyError) as exc:
            self.repository.fail_ai_run(run.id, str(exc))
            raise ValueError(f"AI 输出未通过结构化校验：{exc}") from exc

    @staticmethod
    def _score_niches(
        skills: list[str], resources: list[str], weekly_hours: int
    ) -> list[dict[str, Any]]:
        """使用透明规则生成三个候选赛道及评分依据。"""

        skill = skills[0] if skills else "专业经验"
        resource = resources[0] if resources else "现有素材"
        capacity_score = min(100, 45 + weekly_hours * 4)
        return [
            {
                "name": f"{skill}实战方法",
                "score": min(100, capacity_score + 12),
                "why": "直接复用已有技能，能够持续提供一手过程证据",
                "risk": "容易只讲结论，缺少可复用过程",
                "experiment": "连续两周发布问题拆解与真实复盘各一篇",
            },
            {
                "name": f"{resource}案例拆解",
                "score": min(100, capacity_score + 6),
                "why": "已有资源降低取材成本",
                "risk": "样本可能过少",
                "experiment": "选择三个样本，验证受众最关心的问题类型",
            },
            {
                "name": "AI 应用工程成长记录",
                "score": capacity_score,
                "why": "适合以过程、失败和迭代建立可信度",
                "risk": "需要稳定更新和证据留存",
                "experiment": "用一项真实功能完成从设计到测试的系列内容",
            },
        ]

    @staticmethod
    def _serialize_evidence(item) -> dict[str, Any]:
        """仅向模型提供必要且已脱敏的证据字段。"""

        return {
            "id": item.id,
            "title": item.title,
            "content": item.content,
            "source_type": item.source_type,
            "source_id": item.source_id,
            "observed_at": item.observed_at.isoformat(),
            "confidence": item.confidence,
        }


class PublicationService:
    """负责发布前门禁、幂等计划、人工交接和确定性执行。"""

    def __init__(
        self,
        repository: SQLAlchemyRepository,
        connector: PlatformConnector,
    ) -> None:
        """注入仓储和只负责外部调用的公众号连接器。"""

        self.repository = repository
        self.connector = connector

    def create_plan(self, content_id: str, platform: str, account_id: str) -> tuple[Any, bool]:
        """校验风险并根据动态能力选择真实草稿或人工交接。"""

        if platform not in PLATFORMS:
            raise ValueError("不支持的平台")
        content = self.repository.get_content(content_id)
        if content.risk_status != "passed":
            raise ValueError("内容未通过风险审核，不能创建发布计划")
        version = self.repository.get_current_version(content_id)
        variants = {item.platform: item for item in self.repository.list_variants(content_id)}
        variant = variants.get(platform)
        if variant is None:
            raise ValueError("内容缺少目标平台变体")
        draft_verified = self.repository.is_capability_verified("wechat_official", "DRAFT_CREATE")
        mode = "official_draft" if platform == "wechat_official" and draft_verified else "manual"
        idempotency_source = (
            f"{self.repository.workspace_id}:{platform}:{account_id}:"
            f"{content_id}:{content.current_version}"
        )
        idempotency_key = hashlib.sha256(idempotency_source.encode()).hexdigest()
        handoff_package = {
            "title": variant.title,
            "body": variant.body,
            "tags": variant.tags,
            "canonical_text": version.canonical_text,
            "checklist": [
                "确认目标账号",
                "核对最终正文与素材版权",
                "人工完成平台发布或草稿确认",
                "回填公开链接和实际发布时间",
            ],
            "data_source": DataSourceType.USER_IMPORT.value,
        }
        return self.repository.create_publication_plan(
            content=content,
            platform=platform,
            account_id=account_id,
            mode=mode,
            idempotency_key=idempotency_key,
            handoff_package=handoff_package,
        )

    def approve(self, plan_id: str, actor_id: str) -> Any:
        """创建不可跳过的人工批准记录。"""

        return self.repository.approve_publication_plan(plan_id, actor_id)

    async def execute(self, plan_id: str) -> Any:
        """执行已批准计划；人工模式只生成交接，不调用外部平台。"""

        plan = self.repository.get_publication_plan(plan_id)
        if plan.state != PublicationState.SUBMITTING.value:
            raise ValueError("发布计划必须先进入已排队状态")
        if plan.mode == "manual":
            return self.repository.update_publication(plan.id, PublicationState.MANUAL_HANDOFF)
        if not self.repository.is_capability_verified("wechat_official", "DRAFT_CREATE"):
            return self.repository.update_publication(
                plan.id,
                PublicationState.FAILED,
                error_message="公众号草稿能力未通过真实验证",
            )
        try:
            remote_id = await self.connector.create_draft(plan.handoff_package)
        except TimeoutError:
            return self.repository.update_publication(plan.id, PublicationState.UNKNOWN)
        except Exception as exc:
            return self.repository.update_publication(
                plan.id,
                PublicationState.FAILED,
                error_message=str(exc)[:300],
            )
        return self.repository.update_publication(
            plan.id,
            PublicationState.DRAFT_CREATED,
            remote_id=remote_id,
        )

    async def reconcile(self, plan_id: str) -> Any:
        """对未知结果先查远端状态，禁止直接再次创建草稿。"""

        plan = self.repository.get_publication_plan(plan_id)
        if plan.state != PublicationState.UNKNOWN.value:
            raise ValueError("只有 Unknown 状态允许核对")
        self.repository.update_publication(plan.id, PublicationState.RECONCILING)
        if not plan.remote_id:
            return self.repository.update_publication(
                plan.id,
                PublicationState.FAILED,
                error_message="缺少可核对的远端标识，需要人工检查公众号草稿箱",
            )
        exists = await self.connector.draft_exists(plan.remote_id)
        target = PublicationState.DRAFT_CREATED if exists else PublicationState.FAILED
        return self.repository.update_publication(plan.id, target)
