"""This PC's policy: what an administrator has decided for every user of the PC."""

import ctypes
from ctypes import wintypes
import re
import winreg

import eustace.core.flags  # noqa: F401  (the module before this one: see eustace/__init__.py)

# --- This PC's policy: what an administrator has decided for every user of the PC ---
# Read from HKEY_LOCAL_MACHINE\SOFTWARE\Policies\Eustace, which only an administrator (or Group Policy) can write.
# A policy can only take things away: it names the AI services Eustace may talk to and switches off dev mode,
# auto mode, runs with -p and the command tool. The one thing it can give is instruction files and skills on
# network drives, which are otherwise left alone. With no such key, nothing changes.
#   AllowedHosts               REG_SZ or REG_MULTI_SZ   host names, e.g. "api.genai.mil" (a name also covers its subdomains)
#   DisableDevMode, DisableAutoMode, DisableHeadless, DisableShell, AllowNetworkInstructions   REG_DWORD 1
POLICY_KEY = r"SOFTWARE\Policies\Eustace"
_POLICY_SWITCHES = {"DisableDevMode": "no_devmode", "DisableAutoMode": "no_auto", "DisableHeadless": "no_headless",
                    "DisableShell": "no_shell", "AllowNetworkInstructions": "network_instructions"}
POLICY_SAYS = "This PC's administrator has"   # how every refusal that comes from the policy begins


def _read_policy(problems: list[str] | None = None) -> dict:
    """{"hosts": [...], "no_devmode", "no_auto", "no_headless", "no_shell", "network_instructions": bool}.
    A value of the wrong type counts as not set, and so does a key or value that cannot be read. Those are not
    the same as no policy at all, so each is added to `problems` in words: a policy that is there and is not
    being followed must not look like a PC without one."""
    problems = [] if problems is None else problems
    policy: dict = {"hosts": [], **{field: False for field in _POLICY_SWITCHES.values()}}
    where = "HKEY_LOCAL_MACHINE\\" + POLICY_KEY
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, POLICY_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
    except FileNotFoundError:
        return policy   # no policy on this PC: the usual case
    except Exception as e:
        problems.append(f"the policy key {where} is there but could not be read ({type(e).__name__}: {e}); "
                        "nothing it sets is in force")
        return policy

    def value(name: str):
        try:
            got = winreg.QueryValueEx(key, name)
        except FileNotFoundError:
            return None   # not set
        except Exception as e:
            problems.append(f"the policy value {name} could not be read ({type(e).__name__}: {e}); it is not in force")
            return None
        return got[0] if isinstance(got, tuple) and len(got) == 2 else None

    def wrong(name: str, got, wanted: str) -> None:
        problems.append(f"the policy value {name} is not {wanted} (it is {type(got).__name__}); it is not in force")

    try:
        hosts = value("AllowedHosts")
        if isinstance(hosts, str):
            hosts = re.split(r"[,;\s]+", hosts)
        if isinstance(hosts, list):
            policy["hosts"] = sorted({h.strip().lower().rstrip(".") for h in hosts if isinstance(h, str) and h.strip()})
        elif hosts is not None:
            wrong("AllowedHosts", hosts, "text (REG_SZ or REG_MULTI_SZ)")
        for name, field in _POLICY_SWITCHES.items():
            got = value(name)
            if got is not None and (not isinstance(got, int) or isinstance(got, bool)):
                wrong(name, got, "a number (REG_DWORD)")
            policy[field] = isinstance(got, int) and not isinstance(got, bool) and got == 1
    finally:
        try:
            winreg.CloseKey(key)
        except Exception:
            pass
    return policy


POLICY_PROBLEMS: list[str] = []   # what of the policy could not be read; logged at the start, shown by /status
POLICY = _read_policy(POLICY_PROBLEMS)


def policy_in_force() -> list[str]:
    """What this PC's policy sets, in words, for /status and the support file. [] when there is none."""
    said = []
    if POLICY["hosts"]:
        said.append("AI services allowed: " + ", ".join(POLICY["hosts"]))
    said += [words for field, words in (("no_devmode", "dev mode is off"), ("no_auto", "auto mode is off"),
                                        ("no_headless", "runs with -p are off"), ("no_shell", "commands are off"),
                                        ("network_instructions", "instruction files on network drives are allowed"))
             if POLICY[field]]
    return said


def _host_allowed(host: str) -> bool:
    """Whether the policy lets Eustace talk to this host (always, when the policy names no hosts)."""
    host = (host or "").lower().rstrip(".")
    return not POLICY["hosts"] or any(host == h or host.endswith("." + h) for h in POLICY["hosts"])


def _domain_joined() -> bool:
    """Whether this PC belongs to an organization's domain (NetGetJoinInformation). Any failure reads as no."""
    try:
        netapi = ctypes.WinDLL("netapi32")
        netapi.NetGetJoinInformation.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                                 ctypes.POINTER(ctypes.c_int)]
        netapi.NetGetJoinInformation.restype = wintypes.DWORD
        netapi.NetApiBufferFree.argtypes = [ctypes.c_void_p]
        name, status = ctypes.c_void_p(), ctypes.c_int(0)
        if netapi.NetGetJoinInformation(None, ctypes.byref(name), ctypes.byref(status)) != 0:
            return False
        try:
            return status.value == 3   # NetSetupDomainName
        finally:
            netapi.NetApiBufferFree(name)
    except Exception:
        return False


DEV_HOST = "generativelanguage.googleapis.com"


def _devmode_refusal(joined: bool) -> str:
    """Why --devmode may not start here, or "". Dev mode sends what Eustace reads to a public service, so it is
    not for a PC that belongs to an organization, nor for one whose policy says no or names other services."""
    if POLICY["no_devmode"]:
        return f"{POLICY_SAYS} switched dev mode off. Start Eustace without --devmode."
    if not _host_allowed(DEV_HOST):
        return f"{POLICY_SAYS} limited Eustace to these AI services: {', '.join(POLICY['hosts'])}. Dev mode uses another one."
    if joined:
        return ("--devmode is for testing Eustace on a PC of your own: it sends what Eustace reads to a public AI "
                "service. This PC belongs to an organization's domain, so dev mode does not start here.")
    return ""
