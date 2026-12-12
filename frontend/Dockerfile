FROM node:20-alpine AS build
WORKDIR /src
COPY package*.json ./
RUN npm ci --legacy-peer-deps
COPY . .
ARG REACT_APP_API_BASE_URL=https://api.codetrend.com/tradelab
ENV REACT_APP_API_BASE_URL=$REACT_APP_API_BASE_URL CI=false GENERATE_SOURCEMAP=false
RUN npm run build

FROM caddy:2-alpine
COPY --from=build /src/build /srv
COPY Caddyfile /etc/caddy/Caddyfile
EXPOSE 80
