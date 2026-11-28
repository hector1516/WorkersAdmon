-- 0077 — Bot de WhatsApp: adjuntos entrantes y estado de las acciones
--
-- Qué cambia:
--   `HUB_BotAdjuntos` guarda la foto o el documento que llega por WhatsApp y
--   que el bot puede usar en una acción (hoy, la foto del ticket de OxxoGas).
--   El archivo se descarga de OpenWA y queda en disco; aquí se guarda la
--   referencia: `Ruta`, `MimeType` y `Nombre`. `Usado = 1` marca el adjunto
--   que ya se consumió en un ticket, para no volver a usarlo.
--
--   `HUB_BotAcciones` es la memoria de la conversación Y la bitácora de lo que
--   el bot ejecutó. `Paso` dice dónde va el flujo (`foto`, `folio`, `estacion`,
--   `confirmar`) o cómo terminó (`hecho`, `cancelado`, `duplicado`, `error`).
--   `Datos` es el JSON con lo que se lleva capturado (NVARCHAR(MAX): un folio,
--   una estación y la referencia al adjunto caben de sobra).
--
--   Una fila por intento: la más reciente del chat es la que manda. Cuando su
--   `Paso` es final, el chat no tiene acción en curso y la fila se queda como
--   registro para el panel (`GET /api/panel/bot/acciones`).
--
-- Idempotente: se puede ejecutar más de una vez.
IF OBJECT_ID('dbo.HUB_BotAdjuntos', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.HUB_BotAdjuntos (
        Id         INT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_HUB_BotAdjuntos PRIMARY KEY,
        ChatId     VARCHAR(80)      NULL,
        IdUsuario  INT              NULL,
        IdMensaje  VARCHAR(120)     NULL,
        Tipo       VARCHAR(20)      NULL,
        Nombre     NVARCHAR(200)    NULL,
        MimeType   VARCHAR(100)     NULL,
        Ruta       NVARCHAR(400)    NULL,
        Fecha      DATETIME         NOT NULL
            CONSTRAINT DF_HUB_BotAdjuntos_Fecha DEFAULT GETDATE(),
        Usado      BIT              NOT NULL
            CONSTRAINT DF_HUB_BotAdjuntos_Usado DEFAULT 0
    );
    PRINT 'HUB_BotAdjuntos creada';
END
ELSE
    PRINT 'HUB_BotAdjuntos ya existe';
GO

IF OBJECT_ID('dbo.HUB_BotAcciones', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.HUB_BotAcciones (
        Id          INT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_HUB_BotAcciones PRIMARY KEY,
        ChatId      VARCHAR(80)      NULL,
        IdUsuario   INT              NULL,
        Accion      VARCHAR(40)      NOT NULL,
        Paso        VARCHAR(20)      NOT NULL,
        Datos       NVARCHAR(MAX)    NULL,
        Creado      DATETIME         NOT NULL
            CONSTRAINT DF_HUB_BotAcciones_Creado DEFAULT GETDATE(),
        Actualizado DATETIME         NOT NULL
            CONSTRAINT DF_HUB_BotAcciones_Actualizado DEFAULT GETDATE()
    );
    PRINT 'HUB_BotAcciones creada';
END
ELSE
    PRINT 'HUB_BotAcciones ya existe';
GO

-- El estado se lee por chat y la fila más reciente manda.
IF OBJECT_ID('dbo.HUB_BotAcciones', 'U') IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM sys.indexes
                   WHERE name = 'IX_HUB_BotAcciones_Chat'
                     AND object_id = OBJECT_ID('dbo.HUB_BotAcciones'))
    CREATE NONCLUSTERED INDEX IX_HUB_BotAcciones_Chat
        ON dbo.HUB_BotAcciones (ChatId, Id DESC)
        INCLUDE (Accion, Paso, Actualizado);
GO

-- El panel pide los últimos 50 sin recorrer la tabla.
IF OBJECT_ID('dbo.HUB_BotAcciones', 'U') IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM sys.indexes
                   WHERE name = 'IX_HUB_BotAcciones_Creado'
                     AND object_id = OBJECT_ID('dbo.HUB_BotAcciones'))
    CREATE NONCLUSTERED INDEX IX_HUB_BotAcciones_Creado
        ON dbo.HUB_BotAcciones (Creado DESC)
        INCLUDE (ChatId, IdUsuario, Accion, Paso);
GO

-- Limpieza del adjunto ya usado (el archivo vive fuera de la BD).
IF OBJECT_ID('dbo.HUB_BotAdjuntos', 'U') IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM sys.indexes
                   WHERE name = 'IX_HUB_BotAdjuntos_Chat'
                     AND object_id = OBJECT_ID('dbo.HUB_BotAdjuntos'))
    CREATE NONCLUSTERED INDEX IX_HUB_BotAdjuntos_Chat
        ON dbo.HUB_BotAdjuntos (ChatId, Id DESC)
        INCLUDE (Usado, Fecha);
GO

PRINT '0077_bot_adjuntos.sql aplicada'
GO
