# The product page as a container: Caddy serving the one page and its pictures on the port the host gives it.
FROM caddy:2-alpine
COPY Caddyfile /etc/caddy/Caddyfile
COPY index.html /srv/index.html
COPY assets /srv/assets
# The app itself. Not kept in git: build it, put it beside this file, then deploy (see README).
COPY Taset-Neo-Mac.dmg /srv/Taset-Neo-Mac.dmg
# The launch film and install explainer (rendered from video/, not kept in git).
COPY taset-launch.mp4 taset-explainer.mp4 /srv/
