FROM mcr.microsoft.com/dotnet/sdk:9.0 AS build
WORKDIR /src
COPY TradeLab-Backend.csproj .
RUN dotnet restore TradeLab-Backend.csproj
COPY . .
RUN dotnet publish TradeLab-Backend.csproj -c Release -o /out --no-restore

FROM mcr.microsoft.com/dotnet/aspnet:9.0
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /out .
# Live strategy settings are private: mounted at /app/config on the box, never in the image.
RUN mkdir -p config && chown app /app
COPY --chmod=755 <<'SH' /entrypoint.sh
#!/bin/sh
# Link the private strategy settings only when the box mounted them (the app treats the file as optional).
[ -f /app/config/tradingsettings.json ] && ln -sf /app/config/tradingsettings.json /app/tradingsettings.json
exec dotnet TradeLab-Backend.dll "$@"
SH
ENV ASPNETCORE_URLS=http://+:5010 Kestrel__Endpoints__Http__Url=http://0.0.0.0:5010 DOTNET_PRINT_TELEMETRY_MESSAGE=false
USER app
EXPOSE 5010
ENTRYPOINT ["/entrypoint.sh"]
