#!/bin/sh
# The Flatpak's entry point (/app/bin/mornye): runs the one-folder desktop
# build in /app/lib/mornye, as the AppImage's AppRun does.
#
# pywebview is told to use the Qt and QtWebEngine the build carries rather
# than look for GTK bindings, and the native engine is pointed at the
# libmpv built into the Flatpak (core/native_player.py _libmpv_candidates).
export PYWEBVIEW_GUI="${PYWEBVIEW_GUI:-qt}"
export QTWEBENGINE_DISABLE_SANDBOX="${QTWEBENGINE_DISABLE_SANDBOX:-1}"
export MORNYE_LIBMPV="${MORNYE_LIBMPV:-/app/lib/libmpv.so.2}"
exec /app/lib/mornye/Mornye "$@"
