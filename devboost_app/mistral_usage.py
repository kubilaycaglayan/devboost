"""Read Mistral Vibe's billing budget with the installed Vibe runtime.

This standalone helper is executed by Vibe's own Python on the selected host.
It deliberately lets Vibe handle authentication and token refresh; DevBoost
never reads, copies, or prints credentials or starts a model turn.
"""

import asyncio
import json


MISTRAL_VIBE_MISSING = "Mistral Vibe is not installed or its Python environment is unavailable."
MISTRAL_USAGE_UNAVAILABLE = "Mistral usage is unavailable. Check Vibe sign-in and usage permission on this host."


def _model_dump(model):
    return model.model_dump() if model is not None else None


async def _read_billing():
    # Import inside the helper so DevBoost itself remains stdlib-only and the
    # same file can be sent to a remote host with `python -c`.
    from vibe.app_server._billing import HttpBillingGateway
    from vibe.core.config._defaults import DEFAULT_MISTRAL_API_BASE
    from vibe.core.platform_auth._mistral import default_platform_credentials

    credentials = default_platform_credentials("MISTRAL_API_KEY")
    reads = await HttpBillingGateway().read(
        api_base=DEFAULT_MISTRAL_API_BASE,
        credentials=credentials,
        with_budget=True,
    )
    budget = reads.budget.vibe_budget if reads.budget else None
    if budget is None:
        raise ValueError("Mistral Vibe budget unavailable")
    return {
        "subscription": _model_dump(reads.subscription),
        "budget": _model_dump(budget),
    }


def main():
    try:
        result = asyncio.run(_read_billing())
    except ImportError:
        error = MISTRAL_VIBE_MISSING
    except Exception:
        # Do not propagate remote exception text: it can contain auth
        # diagnostics or other host-specific details.
        error = MISTRAL_USAGE_UNAVAILABLE
    else:
        print(json.dumps({"result": result}, separators=(",", ":")))
        return
    print(json.dumps({"error": error}, separators=(",", ":")))


if __name__ == "__main__":
    main()
