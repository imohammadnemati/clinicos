"""Optional Gemini-only spend tracking; this module does not route requests."""

import logging
import math
import os

import redis

from config import REDIS_URL

logger = logging.getLogger(__name__)

DAILY_BUDGET = float(os.getenv("GEMINI_DAILY_BUDGET_USD", "0"))
MONTHLY_BUDGET = float(os.getenv("GEMINI_MONTHLY_BUDGET_USD", "0"))


class CostManager:
    """Track estimated Gemini spend in Redis when Redis is configured."""

    PROVIDER = "gemini"

    def __init__(self):
        self.redis = None
        if REDIS_URL:
            try:
                self.redis = redis.from_url(REDIS_URL, decode_responses=True)
                self.redis.ping()
                logger.info("Gemini cost tracking connected to Redis")
            except Exception:
                logger.exception("Gemini cost tracking unavailable; tracking disabled")
                self.redis = None

    def _validate_provider(self, provider: str) -> None:
        if provider != self.PROVIDER:
            raise ValueError("Clinicos spend tracking supports Gemini only.")

    def _daily_key(self) -> str:
        return "llm:spend:daily:gemini"

    def _monthly_key(self) -> str:
        return "llm:spend:monthly:gemini"

    def record_usage(self, provider: str, estimated_cost: float) -> None:
        self._validate_provider(provider)
        cost = float(estimated_cost)
        if not math.isfinite(cost) or cost < 0:
            raise ValueError("estimated_cost must be a finite non-negative number")
        if not self.redis:
            return
        self.redis.incrbyfloat(self._daily_key(), cost)
        self.redis.expire(self._daily_key(), 48 * 3600)
        self.redis.incrbyfloat(self._monthly_key(), cost)

    def get_daily_spend(self, provider: str) -> float:
        self._validate_provider(provider)
        value = self.redis.get(self._daily_key()) if self.redis else None
        return float(value) if value else 0.0

    def get_monthly_spend(self, provider: str) -> float:
        self._validate_provider(provider)
        value = self.redis.get(self._monthly_key()) if self.redis else None
        return float(value) if value else 0.0

    def get_remaining_budget_score(self, provider: str) -> float:
        self._validate_provider(provider)
        daily = self.get_daily_spend(provider)
        monthly = self.get_monthly_spend(provider)
        daily_ratio = min(1.0, daily / DAILY_BUDGET) if DAILY_BUDGET > 0 else 0.0
        monthly_ratio = min(1.0, monthly / MONTHLY_BUDGET) if MONTHLY_BUDGET > 0 else 0.0
        return max(0.0, min(100.0, (1.0 - max(daily_ratio, monthly_ratio)) * 100.0))

    def reset_daily_spend(self, provider: str) -> None:
        self._validate_provider(provider)
        if self.redis:
            self.redis.delete(self._daily_key())

    def reset_monthly_spend(self, provider: str) -> None:
        self._validate_provider(provider)
        if self.redis:
            self.redis.delete(self._monthly_key())

    def get_spend_summary(self, provider: str) -> dict:
        self._validate_provider(provider)
        return {
            "daily_spend": self.get_daily_spend(provider),
            "monthly_spend": self.get_monthly_spend(provider),
            "daily_budget": DAILY_BUDGET,
            "monthly_budget": MONTHLY_BUDGET,
            "quota_score": self.get_remaining_budget_score(provider),
        }

    def close(self) -> None:
        if self.redis:
            self.redis.close()
            self.redis = None
