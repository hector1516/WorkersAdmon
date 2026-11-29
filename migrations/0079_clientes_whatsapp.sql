-- 0079 — Clientes identificados por teléfono de WhatsApp
--
-- Qué cambia:
--   `HUB_ClientesWhatsapp` liga un teléfono de WhatsApp con un cliente de
--   `Clientes` (la tabla de ECCSA_Admon). El bot la consulta antes de pedir
--   el nombre del cliente: si el número ya está vinculado, sabe quién es.
--
--   * `Telefono` se guarda con los últimos 10 dígitos (solo dígitos). La
--     comparación siempre es contra esos 10, así que da igual si WhatsApp
--     entrega `5218123211516` o `8123211516`.
--   * `Activo` permite desvincular sin borrar el histórico.
--   * `Contacto` es el nombre de la persona que escribe, si se conoce.
--   * El índice único en `Telefono` impide que dos clientes compartan número:
--     un teléfono pertenece a un solo cliente.
--
--   No se siembra ningún teléfono: los vínculos los da de alta una persona
--   desde el panel (`Bot > Clientes`).
--
-- Idempotente: se puede ejecutar más de una vez.

IF OBJECT_ID('dbo.HUB_ClientesWhatsapp', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.HUB_ClientesWhatsapp (
        Id               INT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_HUB_ClientesWhatsapp PRIMARY KEY,
        IdCliente        VARCHAR(20)      NOT NULL,
        Telefono         VARCHAR(20)      NOT NULL,
        Contacto         NVARCHAR(120)    NULL,
        Activo           BIT              NOT NULL
            CONSTRAINT DF_HUB_ClientesWhatsapp_Activo DEFAULT 1,
        FechaActualizado DATETIME         NOT NULL
            CONSTRAINT DF_HUB_ClientesWhatsapp_Fecha DEFAULT GETDATE()
    );
    PRINT 'HUB_ClientesWhatsapp creada';
END
ELSE
    PRINT 'HUB_ClientesWhatsapp ya existe';

-- Un teléfono, un cliente. Se crea aparte para que la migración se pueda
-- volver a correr sin error si la tabla ya estaba.
IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = 'UQ_HUB_ClientesWhatsapp_Telefono'
      AND object_id = OBJECT_ID('dbo.HUB_ClientesWhatsapp'))
BEGIN
    CREATE UNIQUE INDEX UQ_HUB_ClientesWhatsapp_Telefono
        ON dbo.HUB_ClientesWhatsapp (Telefono);
    PRINT 'UQ_HUB_ClientesWhatsapp_Telefono creado';
END

-- Búsqueda por cliente (listar / desvincular desde el panel).
IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = 'IX_HUB_ClientesWhatsapp_IdCliente'
      AND object_id = OBJECT_ID('dbo.HUB_ClientesWhatsapp'))
BEGIN
    CREATE INDEX IX_HUB_ClientesWhatsapp_IdCliente
        ON dbo.HUB_ClientesWhatsapp (IdCliente);
    PRINT 'IX_HUB_ClientesWhatsapp_IdCliente creado';
END
