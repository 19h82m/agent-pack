"""Build hook: `uvx --from git+… agent-pack` runs from a wheel, which holds only Python modules. Copy the pack's files
(the ones bootstrap.py installs into projects) into the wheel under agent_pack_tree/; cli.py runs the scripts there,
so their ROOT, the folder above scripts/, has config/, templates/ and .agents/ as in a checkout. The changelog stays in
the pack (projects do not get it), but the tree carries it: doctor names security releases from it and the upgrade
preview prints its path."""
import shutil
import sys
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

HERE = Path(__file__).resolve().parent
TREE_ONLY = ('docs/agent-pack-changelog.md',)


class BuildWithPackTree(build_py):
    def run(self):
        super().run()
        sys.path.insert(0, str(HERE / 'scripts'))
        import bootstrap
        tree = Path(self.build_lib) / 'agent_pack_tree'
        for rel in bootstrap.pack_paths(HERE) + list(TREE_ONLY):
            target = tree / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HERE / rel, target)  # follows links: a wheel holds no symlinks


setup(cmdclass={'build_py': BuildWithPackTree})
