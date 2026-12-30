-- 0084_horario_2027.sql
-- Horario que entra en vigor el 1 de enero de 2027:
--   Lunes a viernes 08:30-18:30; sabados y domingos descanso.
-- Se crean turnos nuevos y se asignan con vigencia desde 2027-01-01 para no
-- alterar los horarios historicos de 2026. Las asignaciones anteriores se
-- cierran al 31 de diciembre de 2026.

IF NOT EXISTS (SELECT 1 FROM dbo.HUB_Turnos WHERE Nombre = 'Operativo 2027')
BEGIN
    INSERT INTO dbo.HUB_Turnos
        (Nombre, Descripcion, Activo, LV_Entrada, LV_Salida, Sab_Entrada, Sab_Salida,
         Dom_Entrada, Dom_Salida, Tol_Llegada_Min, Tol_Salida_Antes_Min,
         Tol_Salida_Despues_Min, FechaCreacion)
    VALUES
        ('Operativo 2027', 'Lunes a Viernes 8:30-18:30, sabados y domingos descanso',
         1, '08:30', '18:30', NULL, NULL, NULL, NULL, 15, 5, 0, GETDATE());
END
GO

IF NOT EXISTS (SELECT 1 FROM dbo.HUB_Turnos WHERE Nombre = 'Administrativo 2027')
BEGIN
    INSERT INTO dbo.HUB_Turnos
        (Nombre, Descripcion, Activo, LV_Entrada, LV_Salida, Sab_Entrada, Sab_Salida,
         Dom_Entrada, Dom_Salida, Tol_Llegada_Min, Tol_Salida_Antes_Min,
         Tol_Salida_Despues_Min, FechaCreacion)
    VALUES
        ('Administrativo 2027', 'Lunes a Viernes 8:30-18:30, sabados y domingos descanso',
         1, '08:30', '18:30', NULL, NULL, NULL, NULL, 15, 5, 0, GETDATE());
END
GO

-- Asignar el turno 2027 a cada usuario activo que tenga una asignacion vigente
-- al 1 de enero de 2027, conservando la categoria (Operativo / Administrativo).
INSERT INTO dbo.HUB_UsuarioTurno (IdUsuario, IdTurno, FechaDesde, FechaHasta, Activo)
SELECT
    a.IdUsuario,
    CASE
        WHEN a.TurnoNombre LIKE 'Administrativo%' THEN
            (SELECT TOP 1 Id FROM dbo.HUB_Turnos WHERE Nombre = 'Administrativo 2027')
        ELSE
            (SELECT TOP 1 Id FROM dbo.HUB_Turnos WHERE Nombre = 'Operativo 2027')
    END,
    '2027-01-01', NULL, 1
FROM (
    SELECT ut.IdUsuario, t.Nombre AS TurnoNombre
    FROM dbo.HUB_UsuarioTurno ut
    JOIN dbo.HUB_Turnos t ON t.Id = ut.IdTurno
    WHERE ut.Activo = 1
      AND ut.FechaDesde < '2027-01-01'
      AND (ut.FechaHasta IS NULL OR ut.FechaHasta >= '2027-01-01')
) a
WHERE NOT EXISTS (
    SELECT 1 FROM dbo.HUB_UsuarioTurno x
    WHERE x.IdUsuario = a.IdUsuario
      AND x.Activo = 1
      AND x.FechaDesde = '2027-01-01'
);
GO

-- Cerrar las asignaciones anteriores al 31 de diciembre de 2026.
UPDATE dbo.HUB_UsuarioTurno
SET FechaHasta = '2026-12-31'
WHERE Activo = 1
  AND FechaDesde < '2027-01-01'
  AND FechaHasta IS NULL;
GO

-- Catalogo de horarios de la vista de Horarios (legacy / Mi Asistencia).
UPDATE dbo.HUB_AsistenciaHorarioDias
SET HoraEntrada = '08:30', HoraSalida = '18:30', Descanso = 0
WHERE DiaSemana BETWEEN 1 AND 5 AND Descanso = 0;
GO

UPDATE dbo.HUB_AsistenciaHorarioDias
SET HoraEntrada = NULL, HoraSalida = NULL, ComidaMin = 0, Descanso = 1
WHERE DiaSemana IN (6, 7);
GO

PRINT '0084_horario_2027.sql aplicada';
GO
