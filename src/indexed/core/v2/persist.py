"""Crash-safe publication of v2 create and update generations."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from loguru import logger

from indexed.utils.publish_lock import publishing


def replace_dir(staging: Path, dest: Path) -> None:
    """Atomically swap the built ``staging`` dir into ``dest``'s place.

    If ``dest`` already exists it is first moved aside to ``dest.trash-<pid>``
    (a cheap rename, not a copy) so BOTH the old and the new data are present
    on disk simultaneously until the final rename; the trash copy is removed
    only after the swap succeeds. If the swap rename fails, the moved-aside
    original is renamed back so the ORIGINAL collection is restored, then the
    error re-raises. When ``dest`` does not exist, the staging dir is renamed
    straight into place.

    The renames run under the publication lock, so no reader sees the moment
    without a canonical directory. The cleanup needs no lock.
    """
    staging = Path(staging)
    dest = Path(dest)

    trash = dest.with_name(f"{dest.name}.trash-{os.getpid()}")
    with publishing(dest):
        if not dest.exists():
            os.rename(staging, dest)
            return
        os.rename(dest, trash)
        try:
            os.rename(staging, dest)
        except Exception as swap_error:
            try:
                os.rename(trash, dest)
            except OSError as rollback_error:
                logger.warning(
                    f"replace_dir rollback failed after swap error "
                    f"({swap_error!r}): original collection may be stranded at "
                    f"{str(trash)!r} and the built replacement at "
                    f"{str(staging)!r} ({rollback_error!r})"
                )
            else:
                logger.warning(
                    f"replace_dir swap failed ({swap_error!r}); rolled back "
                    f"{dest.name!r} to its original contents, but the built "
                    f"replacement remains stranded at {str(staging)!r}"
                )
            raise
    shutil.rmtree(trash, ignore_errors=True)
    if trash.exists():
        logger.warning(
            f"replace_dir: residual trash directory left behind at {str(trash)!r}"
        )


__all__ = ["replace_dir"]
