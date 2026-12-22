# Hosts often mount a disk that only root can write to. Hand /data to the "dashboard" user,
# then run the command as that user, so that the dashboard itself never runs as root.
set -e
if [ "$(id -u)" = 0 ]; then
    mkdir -p /data
    chown -R dashboard:dashboard /data
    exec setpriv --reuid=dashboard --regid=dashboard --init-groups "$@"
fi
exec "$@"
