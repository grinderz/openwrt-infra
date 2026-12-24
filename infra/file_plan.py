"""Plan OpenWrt uploads locally before scheduling any pyinfra operations."""

from pathlib import Path


def parse_entry(entry):
    """'<pattern>[:mode[:user[:group]]][@boot][@keep]' ->
    (pattern, mode, user, group, boot, keep), absent fields None."""
    boot = keep = False
    while True:
        if entry.endswith('@boot'):
            entry, boot = entry[: -len('@boot')], True
        elif entry.endswith('@keep'):
            entry, keep = entry[: -len('@keep')], True
        else:
            break
    pattern, *fields = entry.split(':')
    if len(fields) > 3:
        raise ValueError(f'too many fields in pattern {entry!r}')
    mode, user, group = (fields + [''] * 3)[:3]
    if mode and not (len(mode) in (3, 4) and all(c in '01234567' for c in mode)):
        raise ValueError(f'invalid mode {mode!r} in pattern {entry!r}')
    return pattern, (mode or None), (user or None), (group or None), boot, keep


def sync_metadata(part):
    return (
        part in {'.stfolder', '.stignore', '.stversions'}
        or part.startswith(('.syncthing.', '~syncthing~'))
        or '.sync-conflict-' in part
    )


def matches(root, pattern):
    """Match regular files inside a tree, skipping symlinks at every level."""
    path = Path(pattern)
    if not path.parts or path.is_absolute() or '..' in path.parts:
        raise ValueError(f'unsafe deploy pattern {pattern!r}')
    if root.is_symlink():
        return
    for src in sorted(root.glob(pattern)):
        rel = src.relative_to(root)
        if any(sync_metadata(part) for part in rel.parts):
            continue
        # A non-recursive glob can follow a directory symlink.
        if src.is_symlink() or any((root / p).is_symlink() for p in rel.parents):
            continue
        if src.is_file():
            yield src, rel.as_posix()


def check_destinations(planned):
    """A router path cannot be both an uploaded file and a directory."""
    paths = [Path(row[1]) for row in planned]
    seen = set()
    for path in paths:
        if '\n' in str(path) or '\r' in str(path):
            raise ValueError('deployment paths must fit on one line')
        if path in seen:
            raise ValueError(f'duplicate deployment destination: {path}')
        seen.add(path)
    for path in paths:
        for parent in path.parents:
            if parent in seen:
                raise ValueError(
                    f'deployment destination conflict: {parent} is a file '
                    f'and a parent of {path}'
                )


def plan_files(name, data):
    """Return (src, dest, mode, user, group, boot, keep) for each upload."""
    if not name or name == '..' or Path(name).name != name or sync_metadata(name):
        raise ValueError(f'invalid host directory {name!r}')
    deploy_dir = Path(data.openwrt_files_dir).expanduser()
    dest_dir = Path(data.openwrt_dest_dir)
    if not dest_dir.is_absolute() or '..' in dest_dir.parts:
        raise ValueError(f'invalid destination {dest_dir}')
    private_dir = Path(data.openwrt_private_dir).expanduser() / name

    planned = []
    for entry in data.deploy.split():
        pattern, mode, user, group, boot, keep = parse_entry(entry)
        matched = list(matches(deploy_dir, pattern))
        if not matched:
            raise ValueError(f'{name}: no files match {pattern!r} in {deploy_dir}')
        for src, rel in matched:
            dest = Path('/') / rel if '/' in rel else dest_dir / rel
            default = '755' if src.stat().st_mode & 0o111 else '644'
            planned.append((src, str(dest), mode or default, user, group, boot, keep))

    for src, rel in matches(private_dir, '**/*'):
        mode = '700' if src.stat().st_mode & 0o111 else '600'
        planned.append((src, f'/{rel}', mode, None, None, False, True))

    check_destinations(planned)
    if not planned:
        raise ValueError(
            f'{name}: nothing to deploy, no `deploy` in [[data.hosts]] '
            f'and no {private_dir}'
        )
    return planned
