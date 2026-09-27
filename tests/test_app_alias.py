"""The app.* legacy namespace aliases moved engine modules to ziro.* —
same module object (no double execution), lazy (no torch at import app)."""
import subprocess
import sys


def test_moved_module_identity():
    import app.fs.tools as legacy  # type: ignore[import-untyped]  # runtime alias of ziro.fs.tools
    import ziro.fs.tools as real

    assert legacy is real


def test_moved_package_identity():
    import app.fs as legacy  # type: ignore[import-untyped]  # runtime alias of ziro.fs
    import ziro.fs as real

    assert legacy is real


def test_import_app_stays_torch_free():
    code = "import app; import sys; assert 'torch' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)


def test_unmoved_modules_untouched():
    import app.onboarding.flow as flow

    assert flow.__name__ == "app.onboarding.flow"
