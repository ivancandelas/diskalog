# SPDX-License-Identifier: GPL-2.0-or-later
import sys


def main():
    from .ui.app import Application
    return Application().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
