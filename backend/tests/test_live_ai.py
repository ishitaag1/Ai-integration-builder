"""Live provider checks. Opt-in (``-m network``); each run makes one small billable call.

Skipped when the provider has no credentials configured.
"""

from __future__ import annotations

import pytest

from app.ai.base import AIError
from app.ai.factory import build_generator
from app.ai.prompts import system_prompt
from app.api.ai import CHECK_TOKEN, ConnectivityCheck

pytestmark = pytest.mark.network


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
async def test_live_structured_output(provider):
    try:
        generator = build_generator(provider)
        result = await generator.generate(
            task="live_check",
            system=system_prompt("You are a connectivity check."),
            prompt=f'Return ok=true and echo="{CHECK_TOKEN}".',
            output_model=ConnectivityCheck,
            max_output_tokens=2_000,
        )
    except AIError as exc:
        if exc.code in ("not_configured", "authentication"):
            pytest.skip(f"{provider} not configured: {exc.message}")
        raise
    assert result.data.ok is True and result.data.echo == CHECK_TOKEN
    assert result.input_tokens > 0 and result.output_tokens > 0
