"""Reads a .env file (NAME=value per line) into the environment, without replacing variables already set, and decides
which environment variables a test plan may read (plan_variable).

Looked for in the current folder, or at TB_ENV_FILE. .env is in .gitignore: keys in it stay on this computer.
See .env.example at the top of the repository for every setting."""
from __future__ import annotations

import os
from pathlib import Path

# What a test plan may never read, whatever TB_PLAN_VARIABLES says: Test Buddy's own settings, and the usual names of
# database, AI, tracker, chat, device cloud, CI, cloud and proxy credentials. A new setting of Test Buddy belongs here
# (a test compares this with the names the code reads).
OWN_PREFIXES = (
    "TB_AI_", "TB_ALLOW", "TB_ANTHROPIC_", "TB_APPROVE_", "TB_CLOUD", "TB_COPILOT_", "TB_DATABASE_", "TB_GEMINI_",
    "TB_IOS_", "TB_JIRA_", "TB_OPENAI_", "TB_PERFECTO_", "TB_PLAN_", "TB_POSTGRES", "TB_SLACK_", "TB_TEAMS_",
    "TB_TRUSTED_", "ANTHROPIC_", "AWS_", "AZURE_", "CI_", "CLAUDE_", "COPILOT_", "DOCKER_", "GEMINI_", "GH_",
    "GITHUB_", "GITLAB_", "GOOGLE_", "JENKINS_", "JIRA_", "KUBE", "MONGO", "MYSQL", "NPM_", "OLLAMA_", "OPENAI_",
    "PERFECTO_", "PG", "PIP_", "POSTGRES", "REDIS_", "SLACK_", "SSH_", "TEAMS_")
OWN_NAMES = frozenset(("TB_DEPLOYMENT", "TB_ENV_FILE", "TB_GRID", "TB_LOAD_TEST_HOSTS", "TB_RUN_URL", "BUILD_URL", "CI"))


class PlanVariableError(ValueError):
    """A test plan names an environment variable it may not read."""


def server_owned(name: str) -> bool:
    name = name.strip().upper()                 # Windows reads names in any case
    return name in OWN_NAMES or name.startswith(OWN_PREFIXES) or name.endswith(("_PROXY", "DATABASE_URL"))


def check_plan_variable(name: str) -> None:
    """Raise PlanVariableError unless the person who runs Test Buddy listed exactly this name in TB_PLAN_VARIABLES.
    The message is the same whether or not the variable exists, so it does not reveal which secrets are set."""
    listed = {n.strip() for n in os.environ.get("TB_PLAN_VARIABLES", "").split(",")}
    if not name or name not in listed or server_owned(name):
        raise PlanVariableError(f"the environment variable {name} may not be read by test plans: the person who runs "
                                "Test Buddy lists the names plans may read in TB_PLAN_VARIABLES (Test Buddy's own "
                                "settings and secrets are always refused)")


def variable_status(name: str) -> str:
    """For a warning before a run, never a value: "ok", "not set" (listed in TB_PLAN_VARIABLES but empty), or
    "not allowed". A name plans may not read is "not allowed" whether or not it exists, as in check_plan_variable."""
    try:
        check_plan_variable(name)
    except PlanVariableError:
        return "not allowed"
    return "ok" if os.environ.get(name) else "not set"


def plan_variable(name: str) -> str:
    """The value of env:NAME in a test plan ("" when it is not set). The only place where a plan's env:NAME is read."""
    check_plan_variable(name)
    return os.environ.get(name, "")


def load_env(path: str | Path | None = None) -> list[str]:
    """Returns the names it set (never the values)."""
    f = Path(path or os.environ.get("TB_ENV_FILE") or ".env")
    if not f.is_file():
        return []
    names = []
    for line in f.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name and name not in os.environ and value:
            os.environ[name] = value
            names.append(name)
    return names
