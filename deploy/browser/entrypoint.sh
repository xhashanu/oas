#!/bin/sh
set -eu

mkdir -p /data/browser_profile
rm -f /data/browser_profile/SingletonLock \
      /data/browser_profile/SingletonCookie \
      /data/browser_profile/SingletonSocket

exec /usr/bin/supervisord -n -c /etc/supervisor/conf.d/supervisord.conf
