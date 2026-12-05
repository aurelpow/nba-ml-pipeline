"""
Runtime environment configuration: the single source of truth for which GCP
project, BigQuery datasets and model bucket a run uses.

Values come from environment variables with prod-safe defaults, so a job that
sets nothing behaves exactly like production did before the dev/prod split.
"""

import os
from dataclasses import dataclass

ENV_PROD: str = "prod"
ENV_DEV: str = "dev"
VALID_ENVS: tuple[str, ...] = (ENV_PROD, ENV_DEV)

DEFAULT_PROJECT_ID: str = "ml-nba-project"
DEFAULT_DATASET: str = "nba_dataset"


class DevWriteError(RuntimeError):
    """Raised when a dev run would write to production data."""


@dataclass(frozen=True)
class PipelineConfig:
    """Resolved runtime configuration.

    Attributes:
        env: 'prod' or 'dev'.
        project_id: GCP project holding the datasets.
        source_dataset: Dataset holding the raw tables (boxscores, players, ...).
        output_dataset: Dataset receiving the outputs (predictions, metrics, evaluations).
        model_bucket: GCS bucket for this environment's models. Optional in prod;
            in dev, model uploads are refused without it.
        allow_dev_raw_writes: In dev, let collectors write raw tables to the output dataset.
    """

    env: str
    project_id: str
    source_dataset: str
    output_dataset: str
    model_bucket: str | None
    allow_dev_raw_writes: bool

    @property
    def is_dev(self) -> bool:
        return self.env == ENV_DEV


def _env_str(name: str, default: str) -> str:
    value = os.getenv(name, "").strip()
    return value or default


def get_config() -> PipelineConfig:
    """Read the configuration from the environment.

    Called on every use (it is cheap) so tests can patch ``os.environ``.

    Returns:
        PipelineConfig: The resolved configuration.

    Raises:
        ValueError: If ENV is set to anything other than 'prod' or 'dev'. A typo
            must never silently fall back to prod.
    """
    env = _env_str("ENV", ENV_PROD).lower()
    if env not in VALID_ENVS:
        raise ValueError(f"Invalid ENV={env!r}: expected one of {VALID_ENVS}.")
    return PipelineConfig(
        env=env,
        project_id=_env_str("GCP_PROJECT_ID", DEFAULT_PROJECT_ID),
        source_dataset=_env_str("BQ_SOURCE_DATASET", DEFAULT_DATASET),
        output_dataset=_env_str("BQ_OUTPUT_DATASET", DEFAULT_DATASET),
        model_bucket=os.getenv("MODEL_BUCKET", "").strip() or None,
        allow_dev_raw_writes=os.getenv("ALLOW_DEV_RAW_WRITES", "").strip().lower() == "true",
    )


def raw_writes_allowed(save_mode: str, config: PipelineConfig | None = None) -> bool:
    """Whether a process that writes raw tables may run.

    Only bq-mode runs in dev are blocked (local CSVs are each developer's own
    copy), unless ALLOW_DEV_RAW_WRITES=true.

    Args:
        save_mode: 'local' or 'bq'.
        config: Configuration to check (defaults to ``get_config()``).

    Returns:
        bool: False when the process must be skipped.
    """
    config = config or get_config()
    if save_mode != "bq" or not config.is_dev:
        return True
    return config.allow_dev_raw_writes
