"""Device clouds (Stage 14): run Android and iPhone plans on a cloud's real phones through its Appium address.

Perfecto first. Everything comes from settings or environment variables; the security token ONLY from an
environment variable, so it is never stored in a plan, a setting, a result or a report (and it is blanked out of
any error message):

    TB_CLOUD=perfecto                     turn the cloud on (or --cloud perfecto, or Devices & settings)
    TB_PERFECTO_CLOUD=mycompany           the cloud name: https://mycompany.perfectomobile.com
                                          (or TB_CLOUD_URL: the full Appium address)
    TB_PERFECTO_TOKEN=...                 the security token (Perfecto: Settings > Security token); PERFECTO_TOKEN,
                                          the name live mode uses, works too
    TB_CLOUD_DEVICE=...                   optional: one device (its device id)
    TB_CLOUD_MODEL=Galaxy S.*             optional: any device of this model (a pattern)
    TB_CLOUD_OS_VERSION=14                optional: the Android or iOS version
    TB_CLOUD_CAPS={"perfecto:options": {"appiumVersion": "2.19.0"}}
                                          optional: extra capabilities as JSON, merged in last (for anything the
                                          cloud wants that Test Buddy does not set; never put the token here)

Apps: the cloud installs apps from its own storage, so the app file is a repository key such as
PRIVATE:my-app.apk or PUBLIC:Demo.ipa (plan "path", --app, or the app file setting), or leave it out to use an
app already installed (Android: app package; iPhone: bundle id).

Perfecto's documentation is followed (https://help.perfecto.io, "Define Perfecto capabilities"): W3C capabilities
with the Perfecto ones in "perfecto:options". Not yet tried against a real Perfecto cloud.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from .redact import BAD_ADDRESS, short_address

PROVIDERS = {"perfecto": "Perfecto"}
TOKEN_ENV = {"perfecto": "TB_PERFECTO_TOKEN"}
TOKEN_ENV_ALSO = {"perfecto": ("PERFECTO_TOKEN",)}      # the name live mode and its generated tests use
REPOSITORY_KEY = re.compile(r"^(PRIVATE|PUBLIC|GROUP):", re.IGNORECASE)


class CloudError(ValueError):
    """The cloud is not set up completely (says what is missing)."""


def is_repository_key(path: str) -> bool:
    """An app in the cloud's own storage (PRIVATE:app.apk), not a file on this computer."""
    return bool(REPOSITORY_KEY.match(path or ""))


@dataclass
class Cloud:
    provider: str
    url: str
    token: str = field(repr=False)
    device: str = ""
    model: str = ""
    os_version: str = ""
    extra: dict = field(default_factory=dict)
    token_from: str = ""                                    # the environment variable the token was read from

    @property
    def label(self) -> str:
        return PROVIDERS.get(self.provider, self.provider.capitalize())

    @property
    def token_env(self) -> str:
        return self.token_from or TOKEN_ENV.get(self.provider, "")

    def capabilities(self, caps: dict, script_name: str = "") -> dict:
        """The session capabilities with the cloud's added. Local-only settings (a local udid) are dropped."""
        out = {k: v for k, v in caps.items() if k not in ("appium:udid",)}
        if self.provider == "perfecto":
            options = {"securityToken": self.token}
            name = re.sub(r"[^A-Za-z0-9_.-]+", "_", script_name).strip("_")[:100]
            if name:
                options["scriptName"] = name                # Perfecto's report name (no spaces allowed)
            if self.model:
                options["model"] = self.model
            out["perfecto:options"] = options
        if self.device:
            out["appium:deviceName"] = self.device          # Perfecto: the device id
        elif self.provider == "perfecto":
            out.pop("appium:deviceName", None)              # a local simulator name means nothing there
        if self.os_version:
            out["appium:platformVersion"] = self.os_version
        for key, value in self.extra.items():               # TB_CLOUD_CAPS last: the person's own choice
            if isinstance(value, dict) and isinstance(out.get(key), dict):
                out[key] = {**out[key], **value}
            else:
                out[key] = value
        if self.provider == "perfecto":
            out["perfecto:options"]["securityToken"] = self.token   # always from the environment variable
        return out

    def redact(self, text: str) -> str:
        return text.replace(self.token, "***") if self.token and text else text

    def describe(self) -> str:
        what = self.device or self.model or "any available device"
        return f"{self.label} ({short_address(self.url)}), device: {what}" + (f", OS {self.os_version}" if self.os_version else "")


def check_cloud_name(name: str) -> None:
    """A cloud name as it may be saved: the name, or the cloud's address with nothing else in it."""
    if name and not re.fullmatch(r"(https?://)?[A-Za-z0-9-]+((\.app)?\.perfectomobile\.com/?)?", name, re.I):
        raise CloudError("This is not a Perfecto cloud name. Give only the first part of "
                         "https://<name>.perfectomobile.com, without a login, a path or anything after a ? or #.")


def cloud_from(settings: dict | None = None, env=None) -> Cloud | None:
    """The cloud to use, from settings (web app, command line) and environment variables; None = local devices.
    Raises CloudError when a cloud is chosen but something is missing."""
    settings, env = settings or {}, os.environ if env is None else env
    provider = str(settings.get("cloud") or env.get("TB_CLOUD", "") or "").strip().lower()
    if provider in ("", "none", "local", "off"):
        return None
    if provider not in PROVIDERS:
        raise CloudError(f"Unknown device cloud '{provider}'. Use: {', '.join(PROVIDERS)}.")
    url = str(settings.get("cloud_url") or env.get("TB_CLOUD_URL", "") or "").strip()
    name = str(settings.get("cloud_name") or env.get("TB_PERFECTO_CLOUD", "") or "").strip()
    if not url and name:
        name = name.replace("https://", "").replace("http://", "").split(".")[0]
        if not re.fullmatch(r"[A-Za-z0-9-]+", name):
            raise CloudError("This is not a Perfecto cloud name (give the first part of "
                             "https://<name>.perfectomobile.com).")
        url = f"https://{name}.perfectomobile.com/nexperience/perfectomobile/wd/hub"
    missing = []
    if not url:
        missing.append("the cloud name (TB_PERFECTO_CLOUD, or Devices & settings) or its address (TB_CLOUD_URL)")
    elif not re.match(r"^https?://", url):
        raise CloudError("The cloud address must start with https://")
    elif short_address(url) == BAD_ADDRESS:
        raise CloudError("The cloud address (TB_CLOUD_URL) is not valid.")
    token, token_from = "", ""
    for name in (TOKEN_ENV[provider],) + TOKEN_ENV_ALSO.get(provider, ()):
        token = str(env.get(name, "") or "").strip()
        if token:
            token_from = name
            break
    if not token:
        also = "".join(f" or {n}" for n in TOKEN_ENV_ALSO.get(provider, ()))
        missing.append(f"the security token in the environment variable {TOKEN_ENV[provider]}{also} "
                       "(set it on this computer; it is never stored by Test Buddy)")
    if missing:
        raise CloudError(f"{PROVIDERS[provider]} is not set up. Missing: " + "; ".join(missing) + ".")
    extra_text = str(env.get("TB_CLOUD_CAPS", "") or "").strip()
    try:
        extra = json.loads(extra_text) if extra_text else {}
        if not isinstance(extra, dict):
            raise ValueError
    except ValueError:
        raise CloudError("TB_CLOUD_CAPS must be a JSON object, e.g. "
                         '{"perfecto:options": {"appiumVersion": "2.19.0"}}') from None
    if "securityToken" in json.dumps(extra):
        raise CloudError(f"Do not put the token in TB_CLOUD_CAPS: it is read from {TOKEN_ENV[provider]} only.")
    return Cloud(provider=provider, url=url.rstrip("/"), token=token,
                 device=str(settings.get("cloud_device") or env.get("TB_CLOUD_DEVICE", "") or "").strip(),
                 model=str(settings.get("cloud_model") or env.get("TB_CLOUD_MODEL", "") or "").strip(),
                 os_version=str(settings.get("cloud_os_version") or env.get("TB_CLOUD_OS_VERSION", "") or "").strip(),
                 extra=extra, token_from=token_from)


def status(settings: dict | None = None, env=None) -> dict:
    """For the readiness check: {name, ok, detail}. Never shows the token."""
    try:
        cloud = cloud_from(settings, env)
    except CloudError as e:
        return {"name": "Device cloud", "ok": False, "detail": str(e)}
    if not cloud:
        return {"name": "Device cloud", "ok": None, "detail": "off (optional: Perfecto with TB_CLOUD=perfecto)"}
    return {"name": "Device cloud", "ok": True,
            "detail": f"{cloud.describe()}; token from {cloud.token_env} (set)"}
