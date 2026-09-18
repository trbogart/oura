import argparse
import gzip
import shutil
from pathlib import Path
from typing import Iterator, List

#SOURCE_DIR = r'C:\Users\trbog\Dropbox\Documents\OSCAR_Data\Profiles\**\Backup\DATALOG'
SOURCE_DIR = r'C:\Users\trbog\Dropbox\Documents\OSCAR20_Data\Profiles\**\Backup\DATALOG'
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
    parser.add_argument('--delete-target-gz', action='store_true',
                         help='Delete any .edf.gz files already present in the target directory')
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


def is_edf_file(file: Path) -> bool:
    name = file.name.lower()
    return name.endswith('.edf') or name.endswith('.edf.gz')


def iter_source_files(source: str) -> Iterator[Path]:
    for root in resolve_source_roots(source):
        if root.is_dir():
            yield from (f for f in root.rglob('*') if f.is_file() and is_edf_file(f))
        elif root.is_file() and is_edf_file(root):
            yield root


def existing_target_edf_names(target: Path) -> set:
    """Names of .edf files already present anywhere in the target tree."""
    if not target.exists():
        return set()
    return {f.name for f in target.rglob('*.edf')}


def copy_datalog_files(source: str, target: Path) -> None:
    copied = 0
    skipped = 0
    existing_names = existing_target_edf_names(target)

    for file in sorted(iter_source_files(source)):
        is_gz = file.name.lower().endswith('.edf.gz')
        dest_name = file.name[:-len('.gz')] if is_gz else file.name
        date = dest_name[:8]
        dest_dir = target / date
        dest_file = dest_dir / dest_name

        if dest_name in existing_names or dest_file.exists():
            skipped += 1
            continue

        dest_dir.mkdir(parents=True, exist_ok=True)
        if is_gz:
            with gzip.open(file, 'rb') as src_f, open(dest_file, 'wb') as dst_f:
                shutil.copyfileobj(src_f, dst_f)
            shutil.copystat(file, dest_file)
            print(f'Unzipped {file} -> {dest_file}')
        else:
            shutil.copy2(file, dest_file)
            print(f'Copied {file} -> {dest_file}')
        copied += 1
        existing_names.add(dest_name)

    print(f'Done. Copied {copied} file(s), skipped {skipped} existing file(s).')


def delete_target_gz_files(target: Path) -> int:
    deleted = 0
    for gz_file in target.rglob('*.edf.gz'):
        gz_file.unlink()
        deleted += 1
        print(f'Deleted {gz_file}')
    return deleted


def main():
    args = parse_args()
    copy_datalog_files(args.source, args.target)

    if args.delete_target_gz:
        deleted = delete_target_gz_files(args.target)
        print(f'Deleted {deleted} existing .edf.gz file(s) from target.')


if __name__ == '__main__':
    main()
