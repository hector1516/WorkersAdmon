-- 0078 — Uso de IA del bot: contador diario y tope
--
-- Qué cambia:
--   `HUB_IaUso` guarda una fila por llamada real a un proveedor de IA
--   (Gemini, OpenRouter u OCR). Sirve para dos cosas:
--     1. medir cuánto se usa la IA y por qué motivo;
--     2. frenar el gasto con `ia_max_dia`, sin apagar el bot: al llegar al
--        tope, las respuestas salen con las reglas de siempre.
--
--   `Motivo` es corto y estable: `redaccion`, `pregunta`, `ocr`.
--   `Proveedor`: `gemini`, `openrouter`.
--   `Ok` distingue las llamadas que contestaron de las que fallaron.
--
-- Idempotente: se puede ejecutar más de una vez.
IF OBJECT_ID('dbo.HUB_IaUso', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.HUB_IaUso (
        Id         INT IDENTITY(1,1) NOT NULL
            CONSTRAINT PK_HUB_IaUso PRIMARY KEY,
        Fecha      DATETIME         NOT NULL
            CONSTRAINT DF_HUB_IaUso_Fecha DEFAULT GETDATE(),
        Proveedor  VARCHAR(30)      NOT NULL,
        Motivo     VARCHAR(40)      NULL,
        IdUsuario  INT              NULL,
        Ok         BIT              NOT NULL
            CONSTRAINT DF_HUB_IaUso_Ok DEFAULT 1
    );
    CREATE INDEX IX_HUB_IaUso_Fecha ON dbo.HUB_IaUso (Fecha);
    PRINT 'HUB_IaUso creada';
END
ELSE
    PRINT 'HUB_IaUso ya existe';

-- Tope diario de llamadas. 250 cubre el piloto con los dos proveedores y deja
-- margen para picos; se cambia desde el panel (Configuración → Bot).
MERGE HUB_Config AS destino
USING (SELECT 'ia_max_dia' AS Clave) AS origen
ON destino.Clave = origen.Clave
WHEN NOT MATCHED THEN
    INSERT (Clave, Valor) VALUES ('ia_max_dia', '250');
