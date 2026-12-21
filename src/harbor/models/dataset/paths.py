import os
import unicodedata
from pathlib import Path


class DatasetPaths:
    """
    Represents the file paths for a dataset directory:

    ├── dataset.toml
    └── metric.py       # optional custom metric script
    """

    MANIFEST_FILENAME = "dataset.toml"
    METRIC_FILENAME = "metric.py"
    README_FILENAME = "README.md"

    def __init__(self, dataset_dir: Path | str):
        raw_path = os.fspath(dataset_dir)
        if not raw_path.strip():
            raise ValueError("Dataset path must not be blank.")
        if any(unicodedata.category(char) == "Cc" for char in raw_path):
            raise ValueError("Dataset path must not contain control characters.")
        self.dataset_dir = Path(raw_path).resolve()

    @property
    def manifest_path(self) -> Path:
        """Path to the dataset.toml manifest file."""
        return self.dataset_dir / self.MANIFEST_FILENAME

    @property
    def metric_path(self) -> Path:
        """Path to the metric.py custom metric script."""
        return self.dataset_dir / self.METRIC_FILENAME

    @property
    def readme_path(self) -> Path:
        """Path to the README.md file."""
        return self.dataset_dir / self.README_FILENAME
