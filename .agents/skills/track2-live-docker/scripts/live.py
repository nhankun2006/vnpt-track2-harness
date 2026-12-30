#!/usr/bin/env python3
"""Run Track 2 with the Docker group already assigned to this Linux user."""
import grp
import os
from pathlib import Path
import pwd
import shlex
import shutil
import subprocess
import sys

KIT = Path(__file__).resolve().parents[4] / "vnptai-track2-kit-public-100" / "kit"
PROBE = ["docker", "info", "--format", "{{.ServerVersion}}"]
USAGE = """live.py check | run TRACK2_RUN_ARGS... | docker DOCKER_ARGS...
run defaults to team_agent.agent:TeamAgent. Paths are relative to kit/."""


def group_command(args):
    return ["sg", "docker", "-c", "exec " + shlex.join(args)]


def probe(command):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=15,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise SystemExit("Docker probe timed out. Check docker context show and DOCKER_HOST.")


def docker_access():
    if not shutil.which("docker"):
        raise SystemExit("Docker CLI missing from PATH.")
    result = probe(PROBE)
    if result.returncode == 0:
        print(f"Docker {result.stdout.strip()} accessible directly", file=sys.stderr)
        return False
    error = result.stderr.strip()
    if "permission denied" in error.lower() and "/run/docker.sock" in error and shutil.which("sg"):
        user = pwd.getpwuid(os.getuid())
        try:
            gid = grp.getgrnam("docker").gr_gid
        except KeyError:
            gid = None
        if gid in os.getgrouplist(user.pw_name, user.pw_gid) and gid not in os.getgroups() + [os.getegid()]:
            retry = probe(group_command(PROBE))
            if retry.returncode == 0:
                print(f"Docker {retry.stdout.strip()} accessible via sg docker", file=sys.stderr)
                return True
            error += "\nsg docker: " + retry.stderr.strip()
    raise SystemExit(error + "\nCheck docker context show, id, getent group docker and socket permissions.")


def main(args):
    if not args or args[0] in ("-h", "--help"):
        print(USAGE)
        return
    mode, *options = args
    if mode not in ("check", "run", "docker") or (mode == "check" and options):
        raise SystemExit(USAGE)
    os.chdir(KIT)
    use_group = docker_access()
    if mode == "check":
        command = ["docker", "compose", "version"]
    elif mode == "docker":
        command = ["docker", *options]
    else:
        cli = KIT / ".venv/bin/track2"
        if not cli.is_file():
            raise SystemExit(f"Missing {cli}. Set up the kit virtual environment first.")
        os.environ["PATH"] = str(cli.parent) + os.pathsep + os.environ["PATH"]
        os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(KIT), os.getenv("PYTHONPATH")]))
        if not any(opt in ("-a", "--agent", "--agent-import-path") or
                   opt.startswith(("--agent=", "--agent-import-path=")) for opt in options):
            options.extend(["--agent-import-path", "team_agent.agent:TeamAgent"])
        command = [str(cli), "run", *options]
    # Only probe twice. Never retry a trial or a Docker operation with side effects.
    if use_group:
        command = group_command(command)
    os.execvp(command[0], command)


if __name__ == "__main__":
    main(sys.argv[1:])
