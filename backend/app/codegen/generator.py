"""Stage 4 orchestration: template files + one AI-written module per supported category."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.ai.service import StructuredGenerator
from app.codegen.ai_modules import GeneratedModule, ModuleContext, build_module_prompt
from app.codegen.render import GeneratedFile, package_name, render_static_files
from app.planning.context import SpecIndex
from app.planning.schemas import IntegrationPlan

MODULE_MAX_OUTPUT_TOKENS = 32_000


@dataclass
class GenerationResult:
    package: str
    files: list[GeneratedFile]
    usages: list[dict] = field(default_factory=list)
    notes: dict[str, list[str]] = field(default_factory=dict)


async def generate_package(
    *,
    app_name: str,
    index: SpecIndex,
    plan: IntegrationPlan,
    plan_version: int,
    accepted: list[str],
    generator: StructuredGenerator,
) -> GenerationResult:
    package = package_name(app_name)
    files = render_static_files(
        package=package,
        app_name=app_name,
        index=index,
        plan=plan,
        plan_version=plan_version,
        accepted=accepted,
    )
    spec_data_source = next(f.content for f in files if f.path.endswith("/spec_data.py"))
    result = GenerationResult(package=package, files=files)

    for cat in plan.categories:
        if not cat.supported:
            continue
        ctx = ModuleContext(package=package, category=cat, all_endpoint_ids=set(index.endpoints))
        system, prompt = build_module_prompt(
            ctx=ctx, plan=plan, index=index, spec_data_source=spec_data_source, accepted=accepted
        )
        out = await generator.generate(
            task=f"codegen:{cat.category}",
            system=system,
            prompt=prompt,
            output_model=GeneratedModule,
            max_output_tokens=MODULE_MAX_OUTPUT_TOKENS,
            validation_context=ctx,
        )
        usage = out.usage_summary()
        usage["category"] = cat.category
        result.usages.append(usage)
        result.notes[cat.category] = out.data.notes
        endpoints = sorted(ctx.endpoint_ids)
        header = (
            f"# Written by AI ({out.provider}/{out.model}) from approved plan version "
            f"{plan_version}.\n# Checked before acceptance. Review before use.\n"
        )
        files.append(
            GeneratedFile(
                f"{package}/{cat.category}.py",
                header + out.data.module_code.strip() + "\n",
                "ai",
                f"Data retrieval for '{cat.category}': {cat.interpretation}",
                endpoints,
            )
        )
        files.append(
            GeneratedFile(
                f"tests/test_{cat.category}.py",
                header + out.data.test_code.strip() + "\n",
                "ai",
                f"Unit tests for '{cat.category}'.",
                endpoints,
            )
        )
    return result
