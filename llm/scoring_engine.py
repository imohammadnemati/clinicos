"""Single-provider Gemini health score; this module never selects providers."""

from typing import Dict

INITIAL_SCORES = {"gemini": 100}


class ScoringEngine:
    """Track Gemini request health for observability, not provider routing."""

    def __init__(self):
        self.scores = INITIAL_SCORES.copy()

    @staticmethod
    def _validate_provider(provider_name: str) -> None:
        if provider_name != "gemini":
            raise ValueError("Clinicos runtime supports Gemini only.")

    def success(self, provider_name: str) -> None:
        self._validate_provider(provider_name)
        self.scores["gemini"] = min(200, self.scores["gemini"] + 1)

    def failure(self, provider_name: str) -> None:
        self._validate_provider(provider_name)
        self.scores["gemini"] = max(0, self.scores["gemini"] - 20)

    def get_score(self, provider_name: str) -> int:
        self._validate_provider(provider_name)
        return self.scores["gemini"]

    def get_all_scores(self) -> Dict[str, int]:
        return self.scores.copy()
