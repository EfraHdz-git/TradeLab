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
RUN mkdir -p config && ln -s /app/config/tradingsettings.json /app/tradingsettings.json
ENV ASPNETCORE_URLS=http://+:5010 Kestrel__Endpoints__Http__Url=http://0.0.0.0:5010 DOTNET_PRINT_TELEMETRY_MESSAGE=false
USER app
EXPOSE 5010
ENTRYPOINT ["dotnet", "TradeLab-Backend.dll"]
