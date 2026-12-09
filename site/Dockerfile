FROM caddy:2.11.4-alpine

COPY Caddyfile /etc/caddy/Caddyfile
COPY index.html /srv/index.html
COPY robots.txt /srv/robots.txt
COPY docs /srv/docs
COPY assets /srv/assets
COPY flash /srv/flash
COPY configurator /srv/configurator
COPY firmware /srv/firmware

EXPOSE 8080
