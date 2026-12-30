-- Migración: seguimiento de compras online (Amazon, MercadoLibre, eBay)
IF NOT EXISTS (SELECT * FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME = 'HUB_Compras')
BEGIN
    CREATE TABLE HUB_Compras (
        Id INT IDENTITY PRIMARY KEY,
        Plataforma VARCHAR(50) NOT NULL,
        Descripcion VARCHAR(255) NOT NULL,
        FechaPedido DATETIME,
        FechaEnviado DATETIME,
        FechaEnReparto DATETIME,
        FechaEntregado DATETIME,
        Estado VARCHAR(30) NOT NULL DEFAULT 'pedido',
        IdCorreoPedido INT,
        IdCorreoEnviado INT,
        IdCorreoEnReparto INT,
        IdCorreoEntregado INT,
        Activo BIT DEFAULT 1,
        FechaCreacion DATETIME DEFAULT GETDATE()
    )
    CREATE INDEX IX_HUB_Compras_Estado ON HUB_Compras(Estado)
    CREATE INDEX IX_HUB_Compras_Plataforma ON HUB_Compras(Plataforma)
    CREATE INDEX IX_HUB_Compras_Fecha ON HUB_Compras(FechaPedido DESC)
END
GO
