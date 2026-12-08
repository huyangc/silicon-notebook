from typing import Protocol


class FeatureGroupStorePort(Protocol):
    """Persistence for a feature's seeded permission group."""

    def ensure_feature_group(
        self, *, setting_key: str, name: str, description: str = ""
    ) -> dict | None: ...

    def get_feature_group_id(self, setting_key: str) -> str | None: ...

