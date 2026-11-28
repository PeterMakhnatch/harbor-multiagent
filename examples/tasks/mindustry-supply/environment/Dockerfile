FROM python:3.12-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl openjdk-21-jdk-headless \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /opt/mindustry /opt/supply/classes /state \
    && chmod 700 /state \
    && curl -fsSL https://github.com/Anuken/Mindustry/releases/download/v160.7/server-release.jar -o /opt/mindustry/server.jar \
    && echo 'f7b899a4038b95b14a824d5f8993984f79d73baa3254c385b6538327f9c0befd  /opt/mindustry/server.jar' | sha256sum -c -

ENV MINDUSTRY_JAR=/opt/mindustry/server.jar \
    SUPPLY_CLASSES=/opt/supply/classes

COPY supply.py runtime.py world.py SupplyLine.java /app/
RUN javac -cp "$MINDUSTRY_JAR" -d "$SUPPLY_CLASSES" /app/SupplyLine.java
WORKDIR /app
