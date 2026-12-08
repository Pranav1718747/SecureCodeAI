"""Planner Agent Implementation.

Analyses repository structure, prioritizes high-risk and static-finding files,
and constructs bounded ScanPlan batches suitable for constrained Render workers.
"""

import os
from typing import Any
import structlog

from ai.agents.base import BaseAgent
from ai.agents.state import WorkflowState, AgentError
from ai.planner.state import ScanPlan
from ai.planner.logic import construct_batches, calculate_risk_priority, classify_file_type

logger = structlog.get_logger(__name__)

# Cap files routed to external LLM per scan so Render Free stays within worker time/memory/TPM limits.
DEFAULT_AI_MAX_FILES_PER_SCAN = 24


class PlannerAgent(BaseAgent):
    """Planner Agent responsible for risk prioritization and bounded AI batch generation."""

    def __init__(
        self,
        model_id: str = None,
        temperature: float = 0.0,
        region_name: str = "us-east-1",
    ) -> None:
        super().__init__(
            model_id=model_id,
            temperature=temperature,
            region_name=region_name,
            max_tokens=4000,
        )

    def generate_plan(self, file_tree: list[str], finding_files: list[str] | None = None) -> ScanPlan:
        """Construct prioritized ScanPlan from repository file tree."""
        logger.info("planner_agent.generate_plan.started", file_count=len(file_tree))

        if not file_tree:
            logger.warning("planner_agent.generate_plan.empty_file_tree")
            return ScanPlan(batches=[], total_files=0, estimated_tokens=0, high_risk_files_count=0)

        finding_set = set(finding_files or [])
        batches = construct_batches(file_tree, max_files_per_batch=50)

        # Bubble files that already triggered deterministic static findings to the front
        if finding_set:
            ordered_files: list[str] = []
            seen: set[str] = set()
            for batch in batches:
                for path in batch.files:
                    if path in finding_set and path not in seen:
                        ordered_files.append(path)
                        seen.add(path)
            for batch in batches:
                for path in batch.files:
                    if path not in seen:
                        ordered_files.append(path)
                        seen.add(path)
            batches = construct_batches(ordered_files, max_files_per_batch=50)

        high_risk_count = sum(
            1
            for path in file_tree
            if calculate_risk_priority(path, classify_file_type(path)) == 1 or path in finding_set
        )
        total_tokens = sum(batch.estimated_tokens for batch in batches)

        plan = ScanPlan(
            batches=batches,
            total_files=len(file_tree),
            estimated_tokens=total_tokens,
            high_risk_files_count=high_risk_count,
        )

        logger.info(
            "planner_agent.generate_plan.completed",
            batch_count=len(batches),
            high_risk_count=high_risk_count,
            total_tokens=total_tokens,
        )
        return plan

    def run(self, state: WorkflowState) -> dict[str, Any]:
        """Execute Planner Agent node within LangGraph workflow."""
        logger.info("planner_agent.run.started", repository_id=str(state.repository_id))
        try:
            plan = self.generate_plan(state.file_tree, finding_files=state.finding_files)

            all_ordered_files: list[str] = []
            for batch in plan.batches:
                all_ordered_files.extend(batch.files)

            max_ai_files = int(os.environ.get("AI_MAX_FILES_PER_SCAN", str(DEFAULT_AI_MAX_FILES_PER_SCAN)))
            if max_ai_files > 0 and len(all_ordered_files) > max_ai_files:
                files_to_scan = all_ordered_files[:max_ai_files]
                skipped_files = all_ordered_files[max_ai_files:]
            else:
                files_to_scan = all_ordered_files
                skipped_files = []

            updated_metadata = state.metadata.model_copy(
                update={
                    "skipped_files": skipped_files,
                    "provider": self.provider,
                    "model_version": self.model_id,
                }
            )

            return {
                "scan_plan": plan,
                "files_to_scan": files_to_scan,
                "total_files": len(files_to_scan),
                "processed_files": 0,
                "metadata": updated_metadata,
            }
        except Exception as e:
            logger.error("planner_agent.run.failed", error=str(e))
            err = AgentError(
                agent_name="PlannerAgent",
                error_code="PLAN_GENERATION_FAILED",
                message=str(e),
            )
            return {"errors": state.errors + [err]}
