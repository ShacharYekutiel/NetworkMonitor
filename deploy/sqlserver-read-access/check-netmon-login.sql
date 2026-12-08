/*
  NetworkMonitor - read-only report of what a monitoring login can do on THIS SQL Server instance.

  THIS SCRIPT CHANGES NOTHING. It only reads catalog views and permission functions. It creates no
  login, user, role, table or job, grants / revokes / denies nothing, and writes only to table
  variables that disappear when the batch ends. A static test in the NetworkMonitor repository
  (backend/tests/test_sqlserver_read_access_script.py) fails the build if a writing statement ever
  appears in this file. It contains no password and needs none.

  How to run: open it in SSMS (or sqlcmd) connected as an administrator of the instance (reading
  other logins' rights and impersonating the login need it), set @login below, and run it as ONE
  batch (it has no GO). Guide: docs/setup/sqlserver-read-access.md (Hebrew: .he.md).

  What it reports (one result set per part, column [part]):
    1. the login (type, disabled, default database);
    2. its explicit server roles and server permissions;
    3. msdb: its user, roles (SQLAgentReaderRole) and the SELECT grants on dbo.backupset,
       dbo.sysjobs and dbo.sysjobhistory;
    4. every online database: its user, roles and database permissions;
    5. the product's own rights check, run AS THE LOGIN (EXECUTE AS LOGIN ... REVERT) with the
       same statements NetworkMonitor sends (architecture IT.10.7): IS_SRVROLEMEMBER,
       fn_my_permissions(NULL, 'SERVER'), and per online database it can open IS_ROLEMEMBER and
       fn_my_permissions(NULL, 'DATABASE');
    6. one line: RESULT: READ-ONLY / RESULT: EXCESS (...) / RESULT: MISSING (...).

  Read sets (as the product): server  CONNECT SQL, CONNECT ANY DATABASE, every VIEW ... permission;
                              database CONNECT, SELECT, SHOWPLAN, every VIEW ... permission.
  Excess: a fixed server role, a server or database permission outside the read set, or one of
  db_owner, db_ddladmin, db_datawriter, db_securityadmin, db_accessadmin in any database.
  Missing: VIEW SERVER STATE, VIEW ANY DEFINITION, CONNECT ANY DATABASE, the msdb user,
  SELECT on msdb.dbo.backupset, and (not on Express: no Agent) SELECT on msdb.dbo.sysjobs and
  msdb.dbo.sysjobhistory (the Agent jobs query reads these tables; SQLAgentReaderRole does not
  grant SELECT on them) and SQLAgentReaderRole.
*/
DECLARE @login sysname = N'netmon_ro';   -- <== the login to check (a SQL login or DOMAIN\account)

SET NOCOUNT ON;
USE [master];   -- the report reads from master; switching the session's database changes nothing

DECLARE @sid varbinary(85), @pid int, @sidhex nvarchar(200), @sql nvarchar(max), @db sysname,
        @i int, @n int, @express bit, @impersonating bit = 0, @impersonated bit = 0,
        @excess nvarchar(max), @missing nvarchar(max), @eff_err nvarchar(2048);

DECLARE @findings TABLE (kind varchar(8) NOT NULL, item nvarchar(max) NOT NULL);
DECLARE @dbs TABLE (id int IDENTITY(1, 1) PRIMARY KEY, name sysname NOT NULL);
DECLARE @dbrows TABLE (database_name sysname NULL, what nvarchar(20) NOT NULL, name nvarchar(256) NULL,
                       state_code char(1) NULL);
DECLARE @eff_roles TABLE (role sysname NOT NULL, is_member int NULL);
DECLARE @eff_server TABLE (permission_name nvarchar(128) NOT NULL);
DECLARE @eff_dbs TABLE (id int IDENTITY(1, 1) PRIMARY KEY, name sysname NOT NULL);
DECLARE @eff_db TABLE (database_name sysname NULL, what nvarchar(20) NOT NULL, name nvarchar(256) NULL);
DECLARE @eff_msdb TABLE (agent_reader int NULL, backupset_select int NULL, sysjobs_select int NULL,
                         sysjobhistory_select int NULL);

SELECT @sid = sid, @pid = principal_id
FROM sys.server_principals
WHERE name = @login AND type IN ('S', 'U', 'G');

IF @sid IS NULL
BEGIN
    SELECT N'RESULT: login not found: ' + @login AS result;
    RETURN;
END;

SET @sidhex = CONVERT(nvarchar(200), @sid, 1);
SET @express = CASE WHEN CAST(SERVERPROPERTY('EngineEdition') AS int) = 4 THEN 1 ELSE 0 END;

/* 1. the login */
SELECT N'1. login' AS [part], name, type_desc, is_disabled, default_database_name,
       CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(128)) AS server_version,
       CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS server_edition
FROM sys.server_principals
WHERE principal_id = @pid;

/* 2. explicit server roles and server permissions (catalog) */
SELECT N'2. server role' AS [part], r.name AS role,
       CASE WHEN r.name IN (N'sysadmin', N'serveradmin', N'securityadmin', N'setupadmin', N'processadmin',
                            N'diskadmin', N'dbcreator', N'bulkadmin') THEN N'EXCESS'
            WHEN r.is_fixed_role = 0 THEN N'user-defined role: see part 5'
            ELSE N'ok' END AS verdict
FROM sys.server_role_members AS m
JOIN sys.server_principals AS r ON r.principal_id = m.role_principal_id
WHERE m.member_principal_id = @pid;

SELECT N'2. server permission' AS [part], p.class_desc, p.permission_name, p.state_desc,
       CASE WHEN p.state = 'D' THEN N'explicitly refused: ok'
            WHEN p.class <> 100 THEN N'not a server-wide permission: see part 5'
            WHEN p.permission_name NOT IN (N'CONNECT SQL', N'CONNECT ANY DATABASE')
                 AND p.permission_name NOT LIKE N'VIEW %' THEN N'EXCESS'
            WHEN p.state = 'W' THEN N'NOTE: may pass the permission on to others (not needed)'
            ELSE N'ok' END AS verdict
FROM sys.server_permissions AS p
WHERE p.grantee_principal_id = @pid;

/* 3 + 4. every online database: the login's user, its roles and database permissions (catalog) */
INSERT INTO @dbs (name)
SELECT name FROM sys.databases WHERE state_desc = N'ONLINE' ORDER BY database_id;

SELECT @i = 1, @n = COUNT(*) FROM @dbs;
WHILE @i <= @n
BEGIN
    SELECT @db = name FROM @dbs WHERE id = @i;
    SET @sql = N'USE ' + QUOTENAME(@db) + N';
SELECT DB_NAME(), N''user'', u.name, NULL FROM sys.database_principals AS u WHERE u.sid = ' + @sidhex + N'
UNION ALL
SELECT DB_NAME(), N''role'', r.name, NULL
FROM sys.database_principals AS u
JOIN sys.database_role_members AS m ON m.member_principal_id = u.principal_id
JOIN sys.database_principals AS r ON r.principal_id = m.role_principal_id
WHERE u.sid = ' + @sidhex + N'
UNION ALL
SELECT DB_NAME(), N''permission'', p.permission_name, p.state
FROM sys.database_principals AS u
JOIN sys.database_permissions AS p ON p.grantee_principal_id = u.principal_id AND p.class = 0
WHERE u.sid = ' + @sidhex + N'
UNION ALL
SELECT DB_NAME(), OBJECT_NAME(p.major_id), p.permission_name, p.state
FROM sys.database_principals AS u
JOIN sys.database_permissions AS p ON p.grantee_principal_id = u.principal_id
WHERE u.sid = ' + @sidhex + N' AND DB_NAME() = N''msdb'' AND p.class = 1 AND p.permission_name = N''SELECT''
  AND p.major_id IN (OBJECT_ID(N''dbo.backupset''), OBJECT_ID(N''dbo.sysjobs''), OBJECT_ID(N''dbo.sysjobhistory''));';
    BEGIN TRY
        INSERT INTO @dbrows (database_name, what, name, state_code) EXEC (@sql);
    END TRY
    BEGIN CATCH
        INSERT INTO @findings (kind, item) VALUES ('NOTE', @db + N': not readable (' + ERROR_MESSAGE() + N')');
    END CATCH;
    SET @i = @i + 1;
END;

SELECT N'3. msdb' AS [part], what, name,
       CASE WHEN what = N'role' AND name = N'SQLAgentReaderRole' THEN N'needed (it includes SQLAgentUserRole)'
            WHEN what = N'role' AND name IN (N'db_owner', N'db_ddladmin', N'db_datawriter', N'db_securityadmin',
                                             N'db_accessadmin') THEN N'EXCESS'
            WHEN what = N'role' AND name = N'SQLAgentOperatorRole' THEN N'NOTE: more than needed (can start jobs)'
            WHEN what IN (N'backupset', N'sysjobs', N'sysjobhistory') AND state_code IN ('G', 'W') THEN N'needed'
            WHEN what = N'permission' AND state_code = 'D' THEN N'explicitly refused: ok'
            WHEN what = N'permission' AND (name IN (N'CONNECT', N'SELECT', N'SHOWPLAN') OR name LIKE N'VIEW %')
                 THEN N'ok'
            WHEN what = N'permission' THEN N'EXCESS'
            ELSE N'ok' END AS verdict
FROM @dbrows
WHERE database_name = N'msdb';

SELECT N'4. database' AS [part], database_name, what, name,
       CASE WHEN what = N'role' AND name IN (N'db_owner', N'db_ddladmin', N'db_datawriter', N'db_securityadmin',
                                             N'db_accessadmin') THEN N'EXCESS'
            WHEN what = N'role' AND name = N'db_datareader' THEN N'NOTE: reads your data (not needed)'
            WHEN what = N'permission' AND state_code = 'D' THEN N'explicitly refused: ok'
            WHEN what = N'permission' AND (name IN (N'CONNECT', N'SELECT', N'SHOWPLAN') OR name LIKE N'VIEW %')
                 THEN N'ok'
            WHEN what = N'permission' THEN N'EXCESS'
            ELSE N'ok' END AS verdict
FROM @dbrows
WHERE database_name <> N'msdb'
ORDER BY database_name, what, name;

/* 5. the product's own check, as the login (read-only statements; impersonation ends with REVERT) */
BEGIN TRY
    EXECUTE AS LOGIN = @login;
    SET @impersonating = 1;

    INSERT INTO @eff_roles (role, is_member)
    SELECT r.role, IS_SRVROLEMEMBER(r.role)
    FROM (VALUES (N'sysadmin'), (N'serveradmin'), (N'securityadmin'), (N'setupadmin'), (N'processadmin'),
                 (N'diskadmin'), (N'dbcreator'), (N'bulkadmin')) AS r(role);

    INSERT INTO @eff_server (permission_name)
    SELECT permission_name FROM fn_my_permissions(NULL, 'SERVER');

    INSERT INTO @eff_dbs (name)
    SELECT name FROM sys.databases
    WHERE state_desc = N'ONLINE' AND HAS_DBACCESS(name) = 1
    ORDER BY database_id;

    SELECT @i = 1, @n = COUNT(*) FROM @eff_dbs;
    WHILE @i <= @n
    BEGIN
        SELECT @db = name FROM @eff_dbs WHERE id = @i;
        SET @sql = N'USE ' + QUOTENAME(@db) + N';
SELECT DB_NAME(), N''role'', r.role FROM (VALUES (N''db_owner''), (N''db_ddladmin''), (N''db_datawriter''),
  (N''db_securityadmin''), (N''db_accessadmin'')) AS r(role) WHERE IS_ROLEMEMBER(r.role) = 1
UNION ALL
SELECT DB_NAME(), N''permission'', permission_name FROM fn_my_permissions(NULL, ''DATABASE'');';
        BEGIN TRY
            INSERT INTO @eff_db (database_name, what, name) EXEC (@sql);
        END TRY
        BEGIN CATCH
            INSERT INTO @findings (kind, item) VALUES ('NOTE', @db + N': the login cannot read its rights here ('
                                                               + ERROR_MESSAGE() + N')');
        END CATCH;
        SET @i = @i + 1;
    END;

    SET @sql = N'USE [msdb];
SELECT IS_ROLEMEMBER(N''SQLAgentReaderRole''), HAS_PERMS_BY_NAME(N''dbo.backupset'', N''OBJECT'', N''SELECT''),
       HAS_PERMS_BY_NAME(N''dbo.sysjobs'', N''OBJECT'', N''SELECT''),
       HAS_PERMS_BY_NAME(N''dbo.sysjobhistory'', N''OBJECT'', N''SELECT'');';
    BEGIN TRY
        INSERT INTO @eff_msdb (agent_reader, backupset_select, sysjobs_select, sysjobhistory_select) EXEC (@sql);
    END TRY
    BEGIN CATCH
        INSERT INTO @findings (kind, item) VALUES ('NOTE', N'msdb: the login cannot open it (' + ERROR_MESSAGE() + N')');
    END CATCH;

    REVERT;
    SET @impersonating = 0;
    SET @impersonated = 1;
END TRY
BEGIN CATCH
    SET @eff_err = ERROR_MESSAGE();
    IF @impersonating = 1
    BEGIN
        REVERT;
        SET @impersonating = 0;
    END;
    INSERT INTO @findings (kind, item) VALUES ('NOTE', N'part 5 not run as the login: ' + @eff_err);
END CATCH;

IF @impersonated = 1
BEGIN
    INSERT INTO @findings (kind, item)
    SELECT 'EXCESS', N'server role ' + role FROM @eff_roles WHERE is_member = 1;

    INSERT INTO @findings (kind, item)
    SELECT 'EXCESS', N'server permission ' + permission_name FROM @eff_server
    WHERE permission_name NOT IN (N'CONNECT SQL', N'CONNECT ANY DATABASE') AND permission_name NOT LIKE N'VIEW %';

    INSERT INTO @findings (kind, item)
    SELECT 'EXCESS', database_name + N': ' + CASE WHEN what = N'role' THEN N'role ' ELSE N'' END + name
    FROM @eff_db
    WHERE what = N'role'
       OR (name NOT IN (N'CONNECT', N'SELECT', N'SHOWPLAN') AND name NOT LIKE N'VIEW %');

    INSERT INTO @findings (kind, item)
    SELECT 'MISSING', x.need
    FROM (VALUES (N'VIEW SERVER STATE'), (N'VIEW ANY DEFINITION'), (N'CONNECT ANY DATABASE')) AS x(need)
    WHERE NOT EXISTS (SELECT 1 FROM @eff_server AS s WHERE s.permission_name = x.need)
      AND NOT (x.need = N'VIEW SERVER STATE'
               AND EXISTS (SELECT 1 FROM @eff_server AS s WHERE s.permission_name = N'VIEW SERVER PERFORMANCE STATE'));

    IF NOT EXISTS (SELECT 1 FROM @dbrows WHERE database_name = N'msdb' AND what = N'user')
        INSERT INTO @findings (kind, item) VALUES ('MISSING', N'msdb user');
    IF EXISTS (SELECT 1 FROM @eff_msdb)
    BEGIN
        INSERT INTO @findings (kind, item)
        SELECT 'MISSING', N'SELECT on msdb.dbo.backupset' FROM @eff_msdb WHERE ISNULL(backupset_select, 0) <> 1;
        INSERT INTO @findings (kind, item)
        SELECT 'MISSING', N'SELECT on msdb.dbo.sysjobs' FROM @eff_msdb
        WHERE @express = 0 AND ISNULL(sysjobs_select, 0) <> 1;
        INSERT INTO @findings (kind, item)
        SELECT 'MISSING', N'SELECT on msdb.dbo.sysjobhistory' FROM @eff_msdb
        WHERE @express = 0 AND ISNULL(sysjobhistory_select, 0) <> 1;
        INSERT INTO @findings (kind, item)
        SELECT 'MISSING', N'msdb role SQLAgentReaderRole' FROM @eff_msdb
        WHERE @express = 0 AND ISNULL(agent_reader, 0) <> 1;
    END;

    SELECT N'5. as the login' AS [part], N'server role' AS what, role AS name FROM @eff_roles WHERE is_member = 1
    UNION ALL
    SELECT N'5. as the login', N'server permission', permission_name FROM @eff_server
    UNION ALL
    SELECT N'5. as the login', database_name + N' ' + what, name FROM @eff_db;
END;

/* 6. the result */
SELECT @excess = COALESCE(@excess + N'; ', N'') + item FROM @findings WHERE kind = 'EXCESS';
SELECT @missing = COALESCE(@missing + N'; ', N'') + item FROM @findings WHERE kind = 'MISSING';

SELECT N'6. notes' AS [part], item FROM @findings WHERE kind = 'NOTE';

SELECT CASE WHEN @impersonated = 0 THEN N'RESULT: NOT CHECKED AS THE LOGIN (see parts 2-4 and the notes)'
            WHEN @excess IS NOT NULL THEN N'RESULT: EXCESS (' + @excess + N')'
            WHEN @missing IS NOT NULL THEN N'RESULT: MISSING (' + @missing + N')'
            ELSE N'RESULT: READ-ONLY' END
       + CASE WHEN @impersonated = 1 AND @excess IS NOT NULL AND @missing IS NOT NULL
              THEN N' + MISSING (' + @missing + N')' ELSE N'' END AS result;
