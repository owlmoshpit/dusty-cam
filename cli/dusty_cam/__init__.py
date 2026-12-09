"""dusty-cam: the `dusty cam` command (camera config, secrets, bundling, OTA staging).

Stdlib only. Installed on its own it is the `dusty-cam` command; installed next
to the dusty core it is also `dusty cam`, through the `dusty.plugins` entry point.
"""
from .plugin import register

__all__ = ['register']
__version__ = '0.1.0'
