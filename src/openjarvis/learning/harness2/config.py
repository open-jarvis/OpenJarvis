from dataclasses import dataclass, field


@dataclass(slots=True)
class Harness2ImproverConfig:
    channel: str = "local"  # local | cloud
    local_model: str = ""
    cloud_model: str = ""
    cloud_engine: str = "cloud"


@dataclass(slots=True)
class Harness2LimitsConfig:
    always_on_char_cap: int = 24000
    obs_trunc: int = 50000
    night_timeout_sec: int = 3600


@dataclass(slots=True)
class Harness2LearningConfig:
    enabled: bool = False
    schedule: str = "0 2 * * *"
    timezone: str = ""
    domain: str = "morning_digest"
    k: int = 1
    mode: str = "parallel"
    max_tasks: int = 1
    lookback_days: int = 7
    improver: Harness2ImproverConfig = field(default_factory=Harness2ImproverConfig)
    limits: Harness2LimitsConfig = field(default_factory=Harness2LimitsConfig)