"""Upload a built site to the webserver over sftp, sending only what changed.

Usage:
    python deploy_sftp.py <local dir> <host>:<remote dir>

<host> is a name from ~/.ssh/config, which holds the address, the user and the key, so nothing
secret passes through this script. The Github workflow writes that config itself.

The server keeps a list of what the previous deploy uploaded, with a hash per file, in
<remote dir>/.deploy-manifest.json. A file goes up when its hash differs from that list, and a
file is deleted only when it is on the list and the build no longer produces it. Files that
came there in another way are left alone. Without a list everything goes up. To force that,
delete the list from the server.

Every file is uploaded under a temporary name and then renamed, so a visitor never gets half a
page. The list goes up last: after a deploy that broke off, the next one does the work again.
"""
import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

MANIFEST = ".deploy-manifest.json"
UPLOAD_NAME = ".deploy-upload"
FILE_MODE = 0o664  # the webserver reads as other, and everyone who deploys shares a group


def sftp(host: str, commands: list):
    """Run the commands in one session. It stops at the first one that fails, unless that
    command starts with a minus sign."""
    batch = "\n".join(commands) + "\n"
    result = subprocess.run(["sftp", "-q", "-b", "-", host], input=batch.encode("utf-8"),
                            stdout=subprocess.DEVNULL)
    if result.returncode:
        sys.exit(f"sftp to {host} stopped with exit code {result.returncode}")


def quoted(path) -> str:
    # between double quotes sftp also takes *, ? and [ literally
    return '"' + str(path).replace("\\", "/") + '"'


def local_files(local_dir: Path) -> dict:
    """Path relative to the site root -> hash, for every file of the build, hidden ones included."""
    return {path.relative_to(local_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(local_dir.rglob("*")) if path.is_file()}


def folders(files) -> set:
    return {str(parent) for file in files for parent in PurePosixPath(file).parents} - {"."}


def previous_files(host: str, remote_dir: str, work_dir: Path) -> dict:
    copy = work_dir / "previous.json"
    sftp(host, [f"-get {quoted(f'{remote_dir}/{MANIFEST}')} {quoted(copy)}"])
    return json.loads(copy.read_text(encoding="utf-8")) if copy.exists() else {}


def put(local_path: Path, remote_dir: str, file: str) -> list:
    upload = quoted(f"{remote_dir}/{UPLOAD_NAME}")
    return [f"put {quoted(local_path)} {upload}", f"rename {upload} {quoted(f'{remote_dir}/{file}')}"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("local_dir", type=Path)
    parser.add_argument("destination", help="<host>:<remote dir>")
    args = parser.parse_args()
    host, _, remote_dir = args.destination.partition(":")
    remote_dir = remote_dir.rstrip("/")

    new = local_files(args.local_dir)
    if "index.html" not in new:
        sys.exit(f"{args.local_dir} has no index.html, so this is not a built site")

    with tempfile.TemporaryDirectory() as temp:
        work_dir = Path(temp)
        old = previous_files(host, remote_dir, work_dir)
        # pages last, so that a page never refers to a stylesheet or image that is not there yet
        changed = sorted((f for f in new if old.get(f) != new[f]), key=lambda f: (f.endswith(".html"), f))
        removed = sorted(set(old) - set(new))
        print(f"{len(new)} files in the build: {len(changed)} to upload, {len(removed)} to delete")
        if not changed and not removed:
            return

        # a folder that exists already, or a file that is gone already, is no reason to stop
        commands = [] if old else [f"-mkdir {quoted(remote_dir)}"]
        commands += [f"-mkdir {quoted(f'{remote_dir}/{d}')}" for d in sorted(folders(changed) - folders(old))]
        for file in changed:
            (args.local_dir / file).chmod(FILE_MODE)
            commands += put(args.local_dir / file, remote_dir, file)
        commands += [f"-rm {quoted(f'{remote_dir}/{file}')}" for file in removed]
        commands += [f"-rmdir {quoted(f'{remote_dir}/{d}')}" for d in sorted(folders(old) - folders(new), reverse=True)]

        manifest = work_dir / "manifest.json"
        manifest.write_text(json.dumps(new, indent=0), encoding="utf-8")
        manifest.chmod(FILE_MODE)
        commands += put(manifest, remote_dir, MANIFEST)
        sftp(host, commands)
    print(f"deployed to {args.destination}")


if __name__ == "__main__":
    main()
