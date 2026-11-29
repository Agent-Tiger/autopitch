"""Copies the two prompt files the engine reads at run time (program.md,
rubric.md) next to its modules, so a normal (non-editable) install has them.
Everything else is declared in pyproject.toml."""
import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildWithPrompts(build_py):
    def run(self) -> None:
        super().run()
        if getattr(self, "editable_mode", False):
            return
        for name in ("program.md", "rubric.md"):
            src = Path(__file__).parent / "src" / name
            Path(self.build_lib).mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, Path(self.build_lib) / name)


setup(cmdclass={"build_py": BuildWithPrompts})
