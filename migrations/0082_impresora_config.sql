-- 0082 — Configuración de impresora Canon para impresión desde WhatsApp
--
-- Agrega las claves de configuración de la impresora de oficina
-- (Canon i-SENSYS MF420 series) para el módulo wa_impresion.
--
-- Idempotente: se puede ejecutar más de una vez.
IF NOT EXISTS (SELECT 1 FROM HUB_Config WHERE Clave = 'impresora_ip')
    INSERT INTO HUB_Config (Clave, Valor) VALUES ('impresora_ip', '10.188.141.28');
ELSE
    UPDATE HUB_Config SET Valor = '10.188.141.28' WHERE Clave = 'impresora_ip';

IF NOT EXISTS (SELECT 1 FROM HUB_Config WHERE Clave = 'impresora_puerto')
    INSERT INTO HUB_Config (Clave, Valor) VALUES ('impresora_puerto', '9100');
ELSE
    UPDATE HUB_Config SET Valor = '9100' WHERE Clave = 'impresora_puerto';

PRINT '0082_impresora_config.sql aplicada'
GO