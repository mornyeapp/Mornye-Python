#!/bin/sh
# The Flatpak's entry point (/app/bin/mornye): the desktop window, from the
# package pip installed into /app on the GNOME runtime's Python.
#
# pywebview is told to use GTK and the runtime's WebKit2GTK, and the native
# engine is pointed at the libmpv built into the Flatpak
# (core/native_player.py _libmpv_candidates).
export PYWEBVIEW_GUI="${PYWEBVIEW_GUI:-gtk}"
export MORNYE_LIBMPV="${MORNYE_LIBMPV:-/app/lib/libmpv.so.2}"
exec python3 -c 'import sys; from mornye.desktop_app import main; sys.argv[0] = "mornye"; main()' "$@"
