CREATE TABLE IF NOT EXISTS samples (
  ts DATETIME NOT NULL,                  -- 5 min bucket start, UTC
  user VARCHAR(64) NOT NULL,
  job_id BIGINT NOT NULL DEFAULT 0,      -- 0 = the user's unreserved part
  kind ENUM('unreserved','claim','booking') NOT NULL,
  grant_mib INT NOT NULL,                -- avg grant (unreserved: avg fair share)
  used_avg_mib INT NOT NULL,
  used_max_mib INT NOT NULL,
  sm_avg_pct TINYINT UNSIGNED NOT NULL,
  idle_pct TINYINT UNSIGNED NOT NULL,
  sm_idle_pct TINYINT UNSIGNED NOT NULL,
  card TINYINT UNSIGNED NOT NULL DEFAULT 0,
  PRIMARY KEY (ts, user, job_id, card)
);
CREATE TABLE IF NOT EXISTS bookings (
  job_id BIGINT PRIMARY KEY,
  user VARCHAR(64) NOT NULL,
  kind ENUM('claim','booking') NOT NULL,
  request_mib INT NOT NULL,
  note TEXT NULL,
  command TEXT NULL,
  submitted DATETIME NULL,
  start DATETIME NULL,
  end DATETIME NULL,
  state VARCHAR(16) NOT NULL,            -- pending approved running done denied cancelled auto_cancel
  grant_min_mib INT NULL,
  grant_avg_mib INT NULL,
  used_avg_mib INT NULL,
  usage_pct TINYINT UNSIGNED NULL,
  idle_pct TINYINT UNSIGNED NULL,
  sm_idle_pct TINYINT UNSIGNED NULL,
  polls INT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS decisions (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  job_id BIGINT NOT NULL,
  decision ENUM('approve','deny','auto_cancel') NOT NULL,
  actor VARCHAR(128) NOT NULL,
  reason TEXT NULL,
  ts DATETIME NOT NULL
);
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS protect_reason TEXT NULL;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS protected TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS limit_mib INT NULL;
ALTER TABLE bookings ADD COLUMN IF NOT EXISTS card TINYINT UNSIGNED NULL;
ALTER TABLE samples ADD COLUMN IF NOT EXISTS card TINYINT UNSIGNED NOT NULL DEFAULT 0;
SET @samples_key = (SELECT IF(COUNT(*) = 0, 'ALTER TABLE samples DROP PRIMARY KEY, ADD PRIMARY KEY (ts, user, job_id, card)', 'DO 0')
  FROM information_schema.KEY_COLUMN_USAGE
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'samples' AND CONSTRAINT_NAME = 'PRIMARY' AND COLUMN_NAME = 'card');
PREPARE samples_key FROM @samples_key;
EXECUTE samples_key;
DEALLOCATE PREPARE samples_key;
CREATE TABLE IF NOT EXISTS user_usage (
  ts DATETIME NOT NULL,                  -- rollup bucket start, UTC
  user VARCHAR(64) NOT NULL,
  anon_avg_mib INT NOT NULL,
  anon_max_mib INT NOT NULL,
  file_avg_mib INT NOT NULL,
  swap_avg_mib INT NOT NULL,
  swap_max_mib INT NOT NULL,
  cpu_avg_milli INT NOT NULL,            -- 1000 = one core
  cpu_max_milli INT NOT NULL,
  mem_stall_ms INT NOT NULL,             -- memory.pressure full total over the bucket
  shmem_avg_mib INT NULL,                -- tmpfs and shared memory, part of file, NULL = not recorded
  ram_max_mib INT NULL,                  -- highest anon plus shmem, NULL = not recorded
  PRIMARY KEY (ts, user)
);
ALTER TABLE user_usage ADD COLUMN IF NOT EXISTS shmem_avg_mib INT NULL;
ALTER TABLE user_usage ADD COLUMN IF NOT EXISTS ram_max_mib INT NULL;
CREATE TABLE IF NOT EXISTS top_processes (
  ts DATETIME NOT NULL,                  -- rollup bucket start, UTC
  user VARCHAR(64) NOT NULL,
  place TINYINT UNSIGNED NOT NULL,       -- 1 = largest RSS of that user
  pid INT NOT NULL,
  name VARCHAR(64) NOT NULL,             -- process or script name, never arguments
  rss_mib INT NOT NULL,                  -- highest seen in the bucket
  age_s INT NOT NULL,
  cpu_milli INT NOT NULL,                -- average over the process lifetime
  PRIMARY KEY (ts, user, place)
);
CREATE TABLE IF NOT EXISTS host_samples (
  ts DATETIME NOT NULL PRIMARY KEY,      -- minute, UTC
  load1 FLOAT NOT NULL,
  cpu_milli INT NOT NULL,
  cpu_total_milli INT NOT NULL,
  mem_total_mib INT NOT NULL,
  mem_avail_mib INT NOT NULL,
  swap_total_mib INT NOT NULL,
  swap_used_mib INT NOT NULL,
  psi_mem_full FLOAT NOT NULL,           -- /proc/pressure avg60 percent
  psi_io_full FLOAT NOT NULL,
  psi_cpu_some FLOAT NOT NULL
);
CREATE TABLE IF NOT EXISTS server_events (
  ts DATETIME NOT NULL,
  kind ENUM('oom_kill','reboot','stall') NOT NULL,
  user VARCHAR(64) NOT NULL DEFAULT '',  -- '' = not attributed to a user
  detail VARCHAR(190) NOT NULL DEFAULT '',
  PRIMARY KEY (ts, kind, user, detail)
);
CREATE TABLE IF NOT EXISTS uptime_checks (
  ts DATETIME NOT NULL,                  -- minute, UTC
  host VARCHAR(64) NOT NULL,
  check_name ENUM('ssh','web') NOT NULL,
  ok TINYINT(1) NOT NULL,
  ms INT NOT NULL,
  PRIMARY KEY (ts, host, check_name)
);
CREATE TABLE IF NOT EXISTS beats (
  ts DATETIME NOT NULL,                  -- minute the gateway saw the beat, UTC
  host VARCHAR(64) NOT NULL,
  PRIMARY KEY (ts, host)
);
ALTER TABLE server_events MODIFY kind ENUM('oom_kill','reboot','stall') NOT NULL;
CREATE TABLE IF NOT EXISTS stall_snapshots (
  ts DATETIME NOT NULL PRIMARY KEY,      -- stall start, or the kill without a stall, UTC
  end_ts DATETIME NOT NULL,
  taken_ts DATETIME NOT NULL,            -- scan shown, the last one before the stall
  doc MEDIUMTEXT NOT NULL                -- JSON, processes by RSS with the killed ones marked
);
CREATE TABLE IF NOT EXISTS disk_usage (
  ts DATETIME NOT NULL,                  -- quarter hour, UTC
  user VARCHAR(64) NOT NULL,             -- 'system' = service accounts and unknown ids
  fs VARCHAR(64) NOT NULL,
  own_mib INT NOT NULL,                  -- files under the user's own uid, charged to quota
  container_mib INT NOT NULL,            -- files under the user's subuids, not charged
  soft_mib INT NOT NULL,                 -- 0 = no limit
  PRIMARY KEY (ts, user, fs)
);
