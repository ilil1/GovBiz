"""Verify local bootstrap paths without touching developer credentials or starting Docker."""

import runpy
import shutil
import subprocess
from pathlib import Path


def test_bootstrap_uses_sibling_scripts_and_keeps_env_beside_compose(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "scripts"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("start_local_ops.py", "init_env.py", "init_ops_env.py"):
        shutil.copyfile(source / name, scripts / name)

    run = subprocess.run
    commands = []

    def intercept(args, **kwargs):
        if args[0] == "docker":
            commands.append(args)
        else:
            return run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", intercept)
    main = runpy.run_path(str(scripts / "start_local_ops.py"))["main"]
    main()
    for name in (".env", ".env.ops"):
        assert (tmp_path / name).stat().st_size > 0
        assert not (scripts / name).exists()
    (tmp_path / ".env").write_text("KEEP=1\n")
    main()
    assert (tmp_path / ".env").read_text() == "KEEP=1\n"
    assert len(commands) == 2
    for command in commands:
        assert command[:2] == ["docker", "compose"]
        assert [command[i + 1] for i, opt in enumerate(command) if opt in ("--env-file", "-f")] == [
            str(tmp_path / name) for name in (".env", ".env.ops", "compose.yaml", "compose.ops.yaml")
        ]
