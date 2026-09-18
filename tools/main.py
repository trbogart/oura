import argparse
import shutil
from pathlib import Path
from typing import Iterator, List

SOURCE_DIR = r'C:\Users\trbog\Dropbox\Documents\OSCAR_Data\Profiles\**\Backup\DATALOG'
TARGET_DIR = r'C:\Users\trbog\Dropbox\Documents\Health & Fitness\Sleep\DATALOG'

WILDCARD_CHARS = set('*?[')


def parse_args():
    parser = argparse.ArgumentParser(
        description='Copy DATALOG files into date-named subfolders, keyed by the '
                     'first 8 characters of each file name (YYYYMMDD). The source may '
                     'contain Ant-style wildcards (*, ?, **).')
    parser.add_argument('-s', '--source', default=SOURCE_DIR,
                         help=f'Source directory or wildcard pattern to search recursively '
                              f'(default: {SOURCE_DIR})')
    parser.add_argument('-t', '--target', default=TARGET_DIR, type=Path,
                         help=f'Target directory under which date subfolders are created '
                              f'(default: {TARGET_DIR})')
    return parser.parse_args()


def resolve_source_roots(source: str) -> List[Path]:
    """Expand a plain path or an Ant-style wildcard pattern (*, ?, **) into concrete paths."""
    parts = Path(source).parts

    for i, part in enumerate(parts):
        if any(ch in part for ch in WILDCARD_CHARS):
            base = Path(*parts[:i]) if i else Path('.')
            pattern = '/'.join(parts[i:])
            return sorted(base.glob(pattern))

    return [Path(source)]


def iter_source_files(source: str) -> Iterator[Path]:
    for root in resolve_source_roots(source):
        if root.is_dir():
            yield from (f for f in root.rglob('*') if f.is_file())
        elif root.is_file():
            yield root


def copy_datalog_files(source: str, target: Path) -> None:
    copied = 0
    skipped = 0

    for file in sorted(iter_source_files(source)):
        date = file.name[:8]
        dest_dir = target / date
        dest_file = dest_dir / file.name

        if dest_file.exists():
            skipped += 1
            continue

        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, dest_file)
        copied += 1
        print(f'Copied {file} -> {dest_file}')

    print(f'Done. Copied {copied} file(s), skipped {skipped} existing file(s).')


def main():
    args = parse_args()
    copy_datalog_files(args.source, args.target)


if __name__ == '__main__':
    main()
