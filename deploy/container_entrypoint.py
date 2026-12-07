"""Prepare the data mount and run the container command as the Folio user."""

import os
from pathlib import Path
import pwd
import sys


def main():
    data = Path("/data")
    if os.environ.get("RAILWAY_SERVICE_ID"):
        if os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") != str(data):
            sys.exit("Attach a Railway persistent volume at /data before starting Folio.")

    if os.geteuid() == 0:
        account = pwd.getpwnam("folio")
        os.chown(data, account.pw_uid, account.pw_gid)
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)

    # Railway starts the volume initializer as root. Streamlit must use the
    # effective service account's home after the privilege drop.
    os.environ["HOME"] = pwd.getpwuid(os.geteuid()).pw_dir
    os.umask(0o077)
    if not os.access(data, os.W_OK | os.X_OK):
        sys.exit("Folio cannot write to /data. Check the volume permissions.")
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
