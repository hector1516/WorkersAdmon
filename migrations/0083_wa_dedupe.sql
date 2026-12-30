-- 0083 · Dedupe central de notificaciones WhatsApp
--
-- Una notificación por evento y destinatario. La clave es de negocio (por
-- ejemplo REPORTE_SERVICIO:123 o KM:7:2026-11-30) y la ventana separa los
-- avisos que legítimamente se repiten (EVENTO, DIA, SEMANA o una fecha ISO).
--
-- Idempotente: se puede ejecutar más de una vez.
-- ============================================================================
IF OBJECT_ID('dbo.HUB_WaDedupe', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.HUB_WaDedupe (
        Clave   NVARCHAR(200) NOT NULL,
        ChatId  NVARCHAR(50)  NOT NULL,
        Ventana NVARCHAR(40)  NOT NULL,
        Creado  DATETIME      NOT NULL
            CONSTRAINT DF_HUB_WaDedupe_Creado DEFAULT GETDATE(),
        CONSTRAINT PK_HUB_WaDedupe PRIMARY KEY (Clave, ChatId, Ventana)
    )
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = 'IX_HUB_WaDedupe_Creado'
      AND object_id = OBJECT_ID('dbo.HUB_WaDedupe')
)
    CREATE NONCLUSTERED INDEX IX_HUB_WaDedupe_Creado
        ON dbo.HUB_WaDedupe (Creado)
GO
