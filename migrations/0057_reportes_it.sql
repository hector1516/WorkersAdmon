-- Migración 0057: Reportes IT (bugs y mejoras reportados por usuarios)
-- Tabla para almacenar reportes de usuarios con screenshot y contexto

CREATE TABLE HUB_ReportesIT (
    Id              INT IDENTITY(1,1) PRIMARY KEY,
    Usuario         VARCHAR(100) NOT NULL,
    App             VARCHAR(50) NOT NULL,
    Pagina          VARCHAR(200) NOT NULL,
    Descripcion     TEXT,
    Screenshot      TEXT,                           -- base64 JPEG
    Contexto        TEXT,                           -- JSON: browser, viewport, timestamp
    Estado          VARCHAR(20) NOT NULL DEFAULT 'abierto',
    NivelAutonomia  VARCHAR(10),                    -- auto / semi / escalate
    SugerenciaIA    TEXT,
    FixAplicado     TEXT,
    CommitHash      VARCHAR(40),
    ArchivosAfectados TEXT,
    AsignadoA       VARCHAR(100),
    FechaReporte    DATETIME NOT NULL DEFAULT GETDATE(),
    FechaClasificacion DATETIME,
    FechaResolucion DATETIME,
    TiempoResolucionMin INT,
    TiempoIA_Min    INT,
    NotasResolucion TEXT,
    AprobadoPor     VARCHAR(100),
    FechaAprobacion DATETIME
);

CREATE INDEX IX_HUB_ReportesIT_Estado ON HUB_ReportesIT(Estado);
CREATE INDEX IX_HUB_ReportesIT_App ON HUB_ReportesIT(App);
CREATE INDEX IX_HUB_ReportesIT_Fecha ON HUB_ReportesIT(FechaReporte);

INSERT INTO schema_migrations (version) VALUES ('0057_reportes_it.sql');