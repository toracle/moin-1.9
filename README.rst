MoinMoin
========

MoinMoin is a wiki engine - a software you can use to run your own wiki site.

This port requires Python 3.11 or newer. The compatibility suite uses Python
3.15 and compares the installed port with upstream MoinMoin on Python 2.7.

From a checkout, use ``pip install .`` for the base package or
``pip install '.[s3]'`` to add the SDK for the optional headless S3 adapter.
See the `port and migration checks <docs/python315-http-acceptance.md>`_ for
development setup and verification commands.
See `deployment compositions <docs/deployment-composition.md>`_ to choose
between the classic filesystem setup, a headless WSGI app, and API Gateway
with Lambda, and to see where S3 or a custom DynamoDB adapter fits.

Documentation
=============

On the Web:

MoinMoin homepage, last seen at: https://moinmo.in/

This page also points to support resources and informations about MoinMoin
development status and plans.

For support, please try the documentation, the homepage, the irc channel
and the mailing list before contacting the MoinMoin authors directly.

Local:

- docs/CHANGES                 for a version history. READ THIS!
- docs/REQUIREMENTS            for a list of requirements.
- docs/INSTALL.html            for installation instructions.
- docs/README.migration        for data conversion instructions.

Note that the code base contains some experimental or unfinished features.
Use them at your own risk. Official features are described on the set of
help pages contained in the distribution wiki.
