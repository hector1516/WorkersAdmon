-- 0075 · Bot de WhatsApp: preguntas y respuestas de la IA de respaldo
--
-- Qué cambia:
--   `HUB_BotPreguntas` guarda cada pregunta que el bot deja a la IA (fase 2),
--   con la respuesta que se mando. Sirve para dos cosas:
--     1. que el dueño vea qué le preguntan y qué contesta (y qué NO pudo
--        contestar, `Resuelta = 0`), para decidir reglas nuevas o datos que
--        faltan;
--     2. no perder la pregunta cuando la IA falla o tarda: se guarda con
--        `Modo = 'sin_respuesta'` y `Respuesta` vacía.
--
--   Lo privado NO se guarda: `wa_ia` ni siquiera llega al modelo.
--
--   `Modo` dice de dónde salió la respuesta: `ia` o `sin_respuesta`.
--   `ChatId` es el chat de WhatsApp (`...@c.us`) y `IdUsuario` el
--   `HUB_Users.Id`; ambos pueden faltar si el origen no los trae.
--
-- Idempotente: se puede ejecutar más de una vez.
IF OBJECT_ID('dbo.HUB_BotPreguntas', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.HUB_BotPreguntas (
        Id         INT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_HUB_BotPreguntas PRIMARY KEY,
        ChatId     VARCHAR(80)    NULL,
        IdUsuario  INT            NULL,
        Pregunta   NVARCHAR(1000) NOT NULL,
        Respuesta  NVARCHAR(2000) NULL,
        Resuelta   BIT            NOT NULL
            CONSTRAINT DF_HUB_BotPreguntas_Resuelta DEFAULT 0,
        Fecha      DATETIME       NOT NULL
            CONSTRAINT DF_HUB_BotPreguntas_Fecha DEFAULT GETDATE(),
        Modo       VARCHAR(20)    NOT NULL
            CONSTRAINT DF_HUB_BotPreguntas_Modo DEFAULT 'ia'
    );
    PRINT 'HUB_BotPreguntas creada';
END
ELSE
    PRINT 'HUB_BotPreguntas ya existe';
GO

-- Consulta del día y del pendiente: «qué preguntaron» y «qué quedó sin
-- respuesta», sin recorrer la tabla completa.
IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name = 'IX_HUB_BotPreguntas_Fecha'
                 AND object_id = OBJECT_ID('dbo.HUB_BotPreguntas'))
    CREATE NONCLUSTERED INDEX IX_HUB_BotPreguntas_Fecha
        ON dbo.HUB_BotPreguntas (Fecha DESC)
        INCLUDE (IdUsuario, Resuelta, Modo);
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes
               WHERE name = 'IX_HUB_BotPreguntas_Pendientes'
                 AND object_id = OBJECT_ID('dbo.HUB_BotPreguntas'))
    CREATE NONCLUSTERED INDEX IX_HUB_BotPreguntas_Pendientes
        ON dbo.HUB_BotPreguntas (Resuelta, Fecha DESC)
        INCLUDE (IdUsuario, Modo);
GO

PRINT '0075_bot_preguntas.sql aplicada'
GO
