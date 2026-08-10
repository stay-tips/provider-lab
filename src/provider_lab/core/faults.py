from provider_lab.models import FaultEffect
from provider_lab.runtime import Runtime


async def consume_fault(
    runtime: Runtime, provider: str, operation: str
) -> tuple[FaultEffect | None, str | None, int]:
    async with runtime.state.lock:
        candidates = sorted(
            (
                rule
                for rule in runtime.state.faults.values()
                if rule.provider == provider and rule.operation == operation
            ),
            key=lambda rule: rule.priority,
            reverse=True,
        )
        if not candidates:
            return None, None, 1

        rule = candidates[0]
        attempt = rule.consumed + 1
        if rule.times is None or rule.consumed < rule.times:
            rule.consumed += 1
            return rule.effect, rule.id, attempt

        effect = rule.then
        del runtime.state.faults[rule.id]
        return effect, rule.id, attempt
