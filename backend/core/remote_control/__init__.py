"""Pairing and end-to-end encryption between a phone and this computer, and the paired devices on the server.

:mod:`core.remote_control.pairing` makes two devices trust each other's keys.
:mod:`core.remote_control.session` encrypts messages between them. Neither has
network, storage or screen code. ``contracts/remote-control/README.md`` is the
protocol that the Swift package shares. :mod:`core.remote_control.registry`
runs on the server: it stores which computers and phones are paired.
"""
