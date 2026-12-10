"""Output guards shared by the standalone v2.2 commands."""
from pathlib import Path


def check_output_location(path, inputs=()):
    path = Path(path).expanduser().resolve()
    parts = [part.casefold() for part in path.parts]
    for left, right in zip(parts, parts[1:]):
        if (left, right) in {("materials", "user_provided"), ("data", "raw")}:
            raise ValueError(f"拒绝向来源快照写入：{path}")
    package = Path(__file__).resolve().parents[1]
    for protected in (package / "codebook", package / "templates", package / "prompts"):
        if path == protected or protected in path.parents:
            raise ValueError(f"拒绝向规则/模板目录写入结果：{path}")
    for source in inputs:
        source = Path(source).expanduser().resolve()
        if path == source or source in path.parents or path in source.parents:
            raise ValueError(f"输出与输入路径重叠：{path} / {source}")
    return path


def new_directory(path, inputs=()):
    path = check_output_location(path, inputs)
    # exist_ok=False also rejects an existing empty directory.
    path.mkdir(parents=True, exist_ok=False)
    return path


def new_file(path, inputs=()):
    path = check_output_location(path, inputs)
    if path.exists():
        raise FileExistsError(f"拒绝覆盖已有文件：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
