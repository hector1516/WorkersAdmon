-- Complemento galeria WhatsApp: tipo/referencia y flujo por menu. Idempotente.
IF COL_LENGTH('dbo.HUB_WhatsAppGalleryState', 'Tipo') IS NULL
  ALTER TABLE dbo.HUB_WhatsAppGalleryState ADD Tipo VARCHAR(30) NULL;
IF COL_LENGTH('dbo.HUB_WhatsAppGalleryState', 'Referencia') IS NULL
  ALTER TABLE dbo.HUB_WhatsAppGalleryState ADD Referencia VARCHAR(100) NULL;
