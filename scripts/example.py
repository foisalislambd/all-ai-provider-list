"""Quick examples for llm_lookup.py"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from llm_lookup import all_providers, get_models, lookup, search_models


def main() -> int:
    # --- Provider details ---
    print("=== Groq provider ===")
    groq = lookup("groq")
    print(groq if isinstance(groq, dict) else f"groq matched {len(groq)} providers")

    # --- All models for a provider ---
    print("\n=== Groq — all supported models ===")
    try:
        groq_models = get_models("groq")
    except ValueError as exc:
        print(f"  unavailable: {exc}")
    else:
        print(f"Total: {groq_models.get('count', 0)} models (source: {groq_models.get('source')})")
        for model in groq_models.get("models") or []:
            print(f"  - {model}")

    # --- Provider + models in one call ---
    print("\n=== OpenRouter with models ===")
    try:
        openrouter = lookup("openrouter", include_models=True)
    except ValueError as exc:
        print(f"  unavailable: {exc}")
    else:
        if isinstance(openrouter, dict):
            print(f"{openrouter.get('name')}: {openrouter.get('models_count', 0)} models")
        else:
            print(f"openrouter matched {len(openrouter)} providers")

    # --- Search model across all providers ---
    print("\n=== Who has 'llama-3.3' models? ===")
    for hit in search_models("llama-3.3")[:5]:
        print(f"  {hit.get('provider')}: {hit.get('match_count')} matches")

    print(f"\n=== Total providers: {len(all_providers())} ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
