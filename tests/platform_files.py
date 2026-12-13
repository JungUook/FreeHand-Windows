"""Real Windows ACLs and directory junctions for filesystem checks without Developer Mode."""
import os
import stat
import subprocess
from pathlib import Path


def grant_users(folder: Path):
    program = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
    subprocess.run([str(program), str(folder), "/grant", "*S-1-5-32-545:(OI)(CI)(M)"], capture_output=True, check=True)


def assert_private(path):
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        return
    # Inherited file permissions are represented by the current user's actual SID, not the OWNER RIGHTS alias.
    script = ("$acl = (Get-Item -LiteralPath $env:FH_FILE -Force).GetAccessControl(); "
              "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
              "$acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | "
              "ForEach-Object { $_.IdentityReference.Value }")
    out = subprocess.check_output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                  env=dict(os.environ, FH_FILE=str(path)))
    user, *grants = out.decode("ascii").splitlines()
    assert grants and set(grants) <= {user, "S-1-3-4", "S-1-5-18", "S-1-5-32-544"}
    assert user in grants or "S-1-3-4" in grants


def link(alias: Path, target: Path) -> Path:
    try:
        alias.symlink_to(target, target_is_directory=target.is_dir())
        return alias
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
    # Junctions exercise real resolution outside the permitted root without requiring file symlink privileges.
    import _winapi
    directory = target if target.is_dir() else target.parent
    _winapi.CreateJunction(str(directory), str(alias))
    return alias if target.is_dir() else alias / target.name


def outside(directory: Path) -> str:
    target = Path(os.environ["SystemRoot"]) / "win.ini" if os.name == "nt" else Path("/etc/hosts")
    return link(directory / "escape", target).relative_to(directory).as_posix()
