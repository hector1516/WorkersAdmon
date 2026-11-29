-- 0079 · Justificaciones de asistencia solicitadas por WhatsApp
--
-- El bot no corrige la asistencia: `HUB_AsistenciaDiaria` se calcula desde la
-- red (`network_scanner`). Cuando alguien llega tarde o falta, puede pedir por
-- WhatsApp que se le justifique el día; la solicitud queda aquí en estado
-- PENDIENTE y un administrador decide después.
--
-- Por qué una tabla aparte y no una columna en HUB_AsistenciaDiaria:
--   · la asistencia ya registrada no se toca (regla del flujo);
--   · una justificación es un documento con su propio estado, motivo y quién
--     la resuelve, no un atributo del cálculo;
--   · `HUB_AsistenciaDiaria` tiene UQ (IdUsuario, Fecha), así que un día solo
--     admite una fila y no cabría más de una solicitud (retardo y falta).
--
--     Tipo    RETARDO | FALTA
--     Estado  PENDIENTE | APROBADA | RECHAZADA
--     Origen  WHATSAPP | MANUAL
--
-- Idempotente: se puede ejecutar más de una vez.
IF OBJECT_ID('dbo.HUB_AsistenciaJustificaciones', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.HUB_AsistenciaJustificaciones (
        Id              INT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_HUB_AsistenciaJustificaciones PRIMARY KEY,
        IdUsuario       INT           NOT NULL,
        Fecha           DATE          NOT NULL,
        Tipo            VARCHAR(20)   NOT NULL,
        Motivo          VARCHAR(500)  NOT NULL,
        Estado          VARCHAR(20)   NOT NULL
            CONSTRAINT DF_HUB_AsistenciaJustificaciones_Estado DEFAULT 'PENDIENTE',
        Origen          VARCHAR(20)   NOT NULL
            CONSTRAINT DF_HUB_AsistenciaJustificaciones_Origen DEFAULT 'WHATSAPP',
        IdAprobador     INT           NULL,
        FechaSolicitud  DATETIME      NOT NULL
            CONSTRAINT DF_HUB_AsistenciaJustificaciones_FechaSolicitud DEFAULT GETDATE(),
        FechaResolucion DATETIME      NULL,
        Observaciones   VARCHAR(500)  NULL,
        CONSTRAINT FK_AsistenciaJust_Usuario
            FOREIGN KEY (IdUsuario) REFERENCES dbo.HUB_Users(Id)
    );
    PRINT 'HUB_AsistenciaJustificaciones creada';
END
ELSE
    PRINT 'HUB_AsistenciaJustificaciones ya existe';
GO

-- Búsqueda por persona y día (el bot revisa si ya hay una PENDIENTE antes de
-- insertar) y por estado (la bandeja del administrador).
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name = 'IX_AsistenciaJust_Usuario_Fecha'
                 AND object_id = OBJECT_ID('dbo.HUB_AsistenciaJustificaciones'))
    CREATE INDEX IX_AsistenciaJust_Usuario_Fecha
        ON dbo.HUB_AsistenciaJustificaciones (IdUsuario, Fecha, Tipo);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name = 'IX_AsistenciaJust_Estado'
                 AND object_id = OBJECT_ID('dbo.HUB_AsistenciaJustificaciones'))
    CREATE INDEX IX_AsistenciaJust_Estado
        ON dbo.HUB_AsistenciaJustificaciones (Estado, FechaSolicitud);
GO

PRINT '0079_asistencia_justificaciones.sql aplicada'
GO
