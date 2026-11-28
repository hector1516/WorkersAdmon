-- 0076 · Métricas del bot de WhatsApp
--
-- Qué cambia:
--   Crea `HUB_BotMetricas`: una fila por interacción del bot que interesa
--   medir. Las preguntas en sí viven en `HUB_BotPreguntas` (migración 0075);
--   aquí solo se guardan contadores para el tablero del panel.
--
--   Pregunta   = el mensaje se interpretó como pregunta
--   Respondida = el bot contestó
--   Escalada   = se pasó a una persona
--   IaOk       = la respuesta salió de la IA y fue buena
--   Detalle    = texto corto para diagnóstico (nunca secretos)
--
-- Idempotente: si la tabla ya existe, no se vuelve a crear.
IF OBJECT_ID('dbo.HUB_BotMetricas', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.HUB_BotMetricas (
        Id         INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
        Fecha      DATETIME2(0) NOT NULL CONSTRAINT DF_HUB_BotMetricas_Fecha DEFAULT (GETDATE()),
        IdUsuario  INT NULL,
        Modo       VARCHAR(20) NULL,
        Pregunta   BIT NOT NULL CONSTRAINT DF_HUB_BotMetricas_Pregunta DEFAULT (0),
        Respondida BIT NOT NULL CONSTRAINT DF_HUB_BotMetricas_Respondida DEFAULT (0),
        Escalada   BIT NOT NULL CONSTRAINT DF_HUB_BotMetricas_Escalada DEFAULT (0),
        IaOk       BIT NOT NULL CONSTRAINT DF_HUB_BotMetricas_IaOk DEFAULT (0),
        Detalle    VARCHAR(200) NULL
    );
END
GO

IF OBJECT_ID('dbo.HUB_BotMetricas', 'U') IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM sys.indexes
                   WHERE name = 'IX_HUB_BotMetricas_Fecha'
                     AND object_id = OBJECT_ID('dbo.HUB_BotMetricas'))
    CREATE INDEX IX_HUB_BotMetricas_Fecha ON dbo.HUB_BotMetricas (Fecha);
GO

PRINT '0076_bot_metricas.sql aplicada'
GO
