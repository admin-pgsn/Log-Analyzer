# PostgreSQL 17 with pgvector (case search) and PostGIS (CDR Analysis: the tower map).
# Same major version and the same data volume as before: only an extension package is added.
FROM pgvector/pgvector:0.8.7-pg17
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-17-postgis-3 \
 && rm -rf /var/lib/apt/lists/*
