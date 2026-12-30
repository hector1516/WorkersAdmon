-- Migración: estado de conversación para subir fotos a la galería desde WhatsApp
IF NOT EXISTS (SELECT * FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = 'HUB_WhatsAppGalleryState')
BEGIN
    CREATE TABLE HUB_WhatsAppGalleryState (
        Id INT IDENTITY PRIMARY KEY,
        IdUsuario INT NOT NULL,
        Telefono VARCHAR(20) NOT NULL,
        MediaId VARCHAR(255) NOT NULL,
        ChatId VARCHAR(50) NOT NULL,
        Estado VARCHAR(20) DEFAULT 'esperando_fecha',
        FechaSeleccionada VARCHAR(10) NULL,
        FechaCreacion DATETIME DEFAULT GETDATE(),
        FechaExpiracion DATETIME
    )
    CREATE INDEX IX_WAGalleryState_Telefono ON HUB_WhatsAppGalleryState(Telefono, Estado)
END
GO
