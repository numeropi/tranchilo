#!/bin/sh
# Installation script for Tranchilo / cropgui
# Copyright (C) 2009 Jeff Epler <jepler@unpythonic.net>
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

PYTHON=python3
PREFIX=
TARGET=
FLAVOR=
USER_INSTALL=0

default_flavor () {
    # Prefer GTK3 via PyGObject (import gtk is legacy PyGTK 2).
    if $PYTHON -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' \
            >/dev/null 2>&1; then
        echo gtk
    elif $PYTHON -c 'import tkinter' >/dev/null 2>&1; then
        echo tk
    else
        echo gtk
    fi
}

site_packages () {
    # Prefer distutils when present (Debian/Ubuntu -> dist-packages).
    # Fall back to sysconfig for Python 3.12+ where distutils was removed.
    $PYTHON -c '
import sys
try:
    from distutils.sysconfig import get_python_lib
    print(get_python_lib())
except Exception:
    import sysconfig
    print(sysconfig.get_path("purelib"))
'
}

usage () {
    cat <<EOF
Usage: ./install.sh [-f tk|gtk] [-u|-p PREFIX] [-P PYTHON] [-t TARGET]
    -f: choose the flavor to install (default: auto-detect GTK3, else tk)
    -u: install to \$HOME (bin, lib/python, share)
    -p: install under PREFIX (e.g. /usr -> PREFIX/bin, site-packages, share)
    -P: Python executable to use (default: python3)
    -t: install inside TARGET (for package building)
EOF
    exit 1
}

while getopts "f:ut:p:P:" opt
do
    case "$opt" in
    f) FLAVOR=$OPTARG ;;
    u) USER_INSTALL=1 ;;
    t) TARGET=$OPTARG ;;
    P) PYTHON=$OPTARG ;;
    p) PREFIX=$OPTARG ;;
    *) usage ;;
    esac
done

if [ -z "$FLAVOR" ]; then FLAVOR=`default_flavor`; fi

if [ "$USER_INSTALL" -eq 1 ]; then
    BINDIR=$HOME/bin
    LIBDIR=$HOME/lib/python
    SHAREDIR=$HOME/share
elif [ -n "$PREFIX" ]; then
    BINDIR=$PREFIX/bin
    SHAREDIR=$PREFIX/share
    LIBDIR=`site_packages`
else
    BINDIR=$HOME/bin
    LIBDIR=$HOME/lib/python
    SHAREDIR=$HOME/share
fi

mkdir -p "$TARGET$BINDIR" "$TARGET$LIBDIR" \
    "$TARGET$SHAREDIR/applications" "$TARGET$SHAREDIR/pixmaps" || exit 1

install --mode=644 tranchilo.desktop "$TARGET$SHAREDIR/applications"
install --mode=644 tranchilo.png "$TARGET$SHAREDIR/pixmaps/tranchilo.png"
# Keep legacy icon name for older docs / leftover cropgui references.
install --mode=644 tranchilo.png "$TARGET$SHAREDIR/pixmaps/cropgui.png"

case $FLAVOR in
gtk)
    echo "Installing gtk version of Tranchilo"
    install --mode=755 tranchilo.py "$TARGET$BINDIR/tranchilo" && \
    install --mode=644 cropgui_common.py filechooser.py cropgui.glade \
        tranchilo.png stock-rotate-90-16.png stock-rotate-270-16.png \
        "$TARGET$LIBDIR"
    APP_BIN=tranchilo
;;
tk)
    echo "Installing tkinter version of cropgui"
    install --mode=755 cropgui.py "$TARGET$BINDIR/cropgui" && \
    install --mode=644 log.py cropgui_common.py "$TARGET$LIBDIR"
    APP_BIN=cropgui
;;
*)
    echo "Unknown flavor $FLAVOR"
    exit 1
;;
esac

if [ $? -ne 0 ]; then exit $?; fi

chmod +x "$TARGET$BINDIR/$APP_BIN"

if [ -z "$TARGET" ] && ! (cd /tmp; $PYTHON -c 'import cropgui_common') > /dev/null 2>&1; then
    echo "*** Failed to import cropgui_common.py"
    echo "    You must add $LIBDIR to PYTHONPATH"
    exit 1
fi

echo "Installed $APP_BIN ($FLAVOR) -> $BINDIR/$APP_BIN (modules: $LIBDIR)"
