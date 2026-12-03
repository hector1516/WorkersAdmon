-- 0081 - Fechas reales de Go Vale para la cronología del ticket
--
-- La lista de Go Vale trae la fecha de creación del vale y el detalle trae
-- los movimientos: Creación, Envío y Redención desde Estación. Esas fechas
-- son las que contabilidad necesita para cotejar el vale contra el ticket y
-- la factura. Hasta ahora el worker leía la fecha de la lista pero no la
-- guardaba, y el detalle no se consultaba.
--
-- Idempotente: se puede ejecutar más de una vez.

IF COL_LENGTH('dbo.HUB_OxxoGas_VouchersCache', 'FechaUsoGoVale') IS NULL
BEGIN
    ALTER TABLE dbo.HUB_OxxoGas_VouchersCache
        ADD FechaUsoGoVale DATETIME NULL;
    PRINT 'HUB_OxxoGas_VouchersCache.FechaUsoGoVale agregada';
END
ELSE
    PRINT 'HUB_OxxoGas_VouchersCache.FechaUsoGoVale ya existe';
GO

IF COL_LENGTH('dbo.HUB_OxxoGas_VouchersCache', 'FechaEnvioGoVale') IS NULL
BEGIN
    ALTER TABLE dbo.HUB_OxxoGas_VouchersCache
        ADD FechaEnvioGoVale DATETIME NULL;
    PRINT 'HUB_OxxoGas_VouchersCache.FechaEnvioGoVale agregada';
END
ELSE
    PRINT 'HUB_OxxoGas_VouchersCache.FechaEnvioGoVale ya existe';
GO

IF COL_LENGTH('dbo.HUB_OxxoGas_VouchersCache', 'FechaDetalleGoVale') IS NULL
BEGIN
    ALTER TABLE dbo.HUB_OxxoGas_VouchersCache
        ADD FechaDetalleGoVale DATETIME NULL;
    PRINT 'HUB_OxxoGas_VouchersCache.FechaDetalleGoVale agregada';
END
ELSE
    PRINT 'HUB_OxxoGas_VouchersCache.FechaDetalleGoVale ya existe';
GO

PRINT '0081_oxxogas_cronologia.sql aplicada'
GO
