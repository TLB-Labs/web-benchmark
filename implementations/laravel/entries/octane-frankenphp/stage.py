"""Stage the shared Laravel build inputs."""

from pathlib import Path
from runpy import run_path


if __name__ == "__main__":
    run_path(str(Path(__file__).resolve().parents[1] / "php-fpm/stage.py"), run_name="__main__")
