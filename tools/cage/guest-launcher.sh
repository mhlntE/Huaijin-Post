#!/bin/sh
set -eu

reject()
{
    printf '%s\n' "hjpost-cage: $1" >&2
    exit 2
}

[ "$#" -eq 2 ] || reject 'provide an absolute project directory and one explicit channel name'
project=$1
channel=$2

case "$project" in
    /) reject 'a dedicated project directory is required' ;;
    /*) ;;
    *) reject 'the project directory must be absolute' ;;
esac

case "$channel" in
    ''|-*|*[!abcdefghijklmnopqrstuvwxyz0123456789-]*)
        reject 'the channel name must be lowercase ASCII letters, digits or hyphens' ;;
esac
[ "${#channel}" -le 48 ] || reject 'the channel name is too long'

physical_project=$(CDPATH='' cd -P "$project" 2>/dev/null && pwd -P) ||
    reject 'the project directory is unavailable'
[ "$physical_project" = "$project" ] || reject 'the project path must be canonical and contain no links'

guest=$project/hjpost-cage-guest
directory=$project/$channel
host=$directory/hjpost-cage-v1.host

[ -f "$guest" ] && [ ! -L "$guest" ] && [ -x "$guest" ] ||
    reject 'the project guest binary is missing or cannot be executed'
[ -d "$directory" ] && [ ! -L "$directory" ] || reject 'the exact channel is unavailable'
[ -f "$host" ] && [ ! -L "$host" ] && [ ! -s "$host" ] ||
    reject 'the exact channel has no valid host marker'

for marker in hjpost-cage-v1.guest hjpost-cage-v1.host-closed hjpost-cage-v1.guest-closed; do
    occupied=$directory/$marker
    if [ -e "$occupied" ] || [ -L "$occupied" ]; then
        reject 'the exact channel was already used or closed'
    fi
done

# The guest checks marker identity and claims the channel exclusively.
exec "$guest" "$directory"
