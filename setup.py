#!/usr/bin/env python
"""
    MoinMoin installer

    @copyright: 2001-2005 by Juergen Hermann <jh@web.de>,
                2006-2020 by MoinMoin:ThomasWaldmann
    @license: GNU GPL, see COPYING for details.
"""

import os
from runpy import run_path

from setuptools import setup

release = run_path("MoinMoin/version.py")["release"]


def isbad(name):
    """Return whether a wiki file or directory should be skipped."""
    return name.startswith(('.', '#')) or name.endswith('.pickle') or name == 'CVS'


def make_data_files(prefix, source):
    """Install the wiki tree below the installation prefix."""
    found = []
    for directory, subdirs, filenames in os.walk(source):
        subdirs[:] = sorted(name for name in subdirs if not isbad(name))
        files = [os.path.join(directory, name) for name in sorted(filenames)
                 if not isbad(name)]
        if files:
            relative_dir = os.path.relpath(directory, source)
            destination = prefix if relative_dir == '.' else os.path.join(prefix, relative_dir)
            found.append((destination, files))
    return found


def make_filelist(package, directory):
    """List package data files relative to their containing package."""
    return sorted(
        os.path.relpath(os.path.join(root, filename), package)
        for root, _, filenames in os.walk(os.path.join(package, directory))
        for filename in filenames
    )


#############################################################################
### Call setup()
#############################################################################

setup_args = {
    'name': "moin",
    'version': release,
    'description': "MoinMoin %s is an easy to use, full-featured and extensible wiki software package" % (release, ),
    'author': "Juergen Hermann et al.",
    'author_email': "moin-user@python.org",
    'download_url': 'https://static.moinmo.in/files/moin-%s.tar.gz' % (release, ),
    'url': "https://moinmo.in/",
    'license': "GNU GPL",
    'long_description': """
    MoinMoin is an easy to use, full-featured and extensible wiki software
    package written in Python. It can fulfill a wide range of roles, such as
    a personal notes organizer deployed on a laptop or home web server,
    a company knowledge base deployed on an intranet, or an Internet server
    open to individuals sharing the same interests, goals or projects.""",
    'classifiers': """Development Status :: 5 - Production/Stable
Environment :: No Input/Output (Daemon)
Environment :: Web Environment
Intended Audience :: Developers
Intended Audience :: System Administrators
Intended Audience :: Education
Intended Audience :: Science/Research
Intended Audience :: End Users/Desktop
Intended Audience :: Information Technology
License :: OSI Approved :: GNU General Public License v2 or later (GPLv2+)
Operating System :: OS Independent
Operating System :: POSIX
Operating System :: POSIX :: BSD
Operating System :: POSIX :: Linux
Operating System :: Unix
Operating System :: MacOS :: MacOS X
Operating System :: Microsoft :: Windows
Programming Language :: Python
Programming Language :: Python :: 3
Programming Language :: Python :: 3.15
Topic :: Internet :: WWW/HTTP :: Dynamic Content
Topic :: Internet :: WWW/HTTP :: WSGI
Topic :: Internet :: WWW/HTTP :: WSGI :: Application
Topic :: Office/Business :: Groupware
Topic :: Text Processing :: Markup""".splitlines(),

    'packages': [
        'jabberbot',
        'MoinMoin',
        'MoinMoin.action',
        'MoinMoin.auth',
        'MoinMoin.auth.openidrp_ext',
        'MoinMoin.config',
        'MoinMoin.converter',
        'MoinMoin.datastruct',
        'MoinMoin.datastruct.backends',
        'MoinMoin.events',
        'MoinMoin.filter',
        'MoinMoin.formatter',
        'MoinMoin.i18n',
        'MoinMoin.i18n.tools',
        'MoinMoin.logfile',
        'MoinMoin.macro',
        'MoinMoin.mail',
        'MoinMoin.parser',
        'MoinMoin.script',
        'MoinMoin.script.account',
        'MoinMoin.script.cli',
        'MoinMoin.script.export',
        'MoinMoin.script.import',
        'MoinMoin.script.index',
        'MoinMoin.script.maint',
        'MoinMoin.script.migration',
        'MoinMoin.script.old',
        'MoinMoin.script.old.migration',
        'MoinMoin.script.old.xmlrpc-tools',
        'MoinMoin.script.server',
        'MoinMoin.script.xmlrpc',
        'MoinMoin.search',
        'MoinMoin.search.Xapian',
        'MoinMoin.search.queryparser',
        'MoinMoin.security',
        'MoinMoin.stats',
        'MoinMoin.support',
        'MoinMoin.support.flup',
        'MoinMoin.support.flup.client',
        'MoinMoin.support.flup.server',
        'MoinMoin.support.passlib',
        'MoinMoin.support.passlib._setup',
        'MoinMoin.support.passlib.crypto',
        'MoinMoin.support.passlib.crypto._blowfish',
        'MoinMoin.support.passlib.crypto.scrypt',
        'MoinMoin.support.passlib.ext',
        'MoinMoin.support.passlib.ext.django',
        'MoinMoin.support.passlib.handlers',
        'MoinMoin.support.passlib.utils',
        'MoinMoin.support.passlib.utils.compat',
        'MoinMoin.support.pygments',
        'MoinMoin.support.pygments.filters',
        'MoinMoin.support.pygments.formatters',
        'MoinMoin.support.pygments.lexers',
        'MoinMoin.support.pygments.styles',
        'MoinMoin.support.secure_cookie',
        'MoinMoin.support.werkzeug',
        'MoinMoin.support.werkzeug.debug',
        'MoinMoin.support.werkzeug.middleware',
        'MoinMoin.support.werkzeug.wrappers',
        'MoinMoin.support.xappy',
        'MoinMoin.support.parsedatetime',
        'MoinMoin.support.parsedatetime.pdt_locales',
        'MoinMoin.theme',
        'MoinMoin.userform',
        'MoinMoin.userprefs',
        'MoinMoin.util',
        'MoinMoin.web',
        'MoinMoin.web.static',
        'MoinMoin.widget',
        'MoinMoin.wikixml',
        'MoinMoin.xmlrpc',

        # all other _tests are missing here, either we have all or nothing:
        #'MoinMoin._tests',
    ],

    'package_dir': {'MoinMoin.i18n': 'MoinMoin/i18n',
                    'MoinMoin.web.static': 'MoinMoin/web/static',
                   },
    'package_data': {'MoinMoin.i18n': ['README', 'Makefile', 'MoinMoin.pot', 'POTFILES.in',
                                       '*.po',
                                       'tools/*',
                                       'jabberbot/*',
                                      ],
                     'MoinMoin.support.passlib': ['_data/wordsets/*.txt'],
                     'MoinMoin.support.werkzeug.debug': ['shared/*'],
                     'MoinMoin.web.static': make_filelist('MoinMoin/web/static', 'htdocs'),
                    },

    'entry_points': {'console_scripts': ['moin = MoinMoin.script.moin:run']},
    'keywords': "wiki web",
    'platforms': ["any"],

    # Copy the wiki tree under the installation prefix's share/moin directory.
    'data_files': make_data_files('share/moin', 'wiki'),
}


if __name__ == '__main__':
    setup(**setup_args)
