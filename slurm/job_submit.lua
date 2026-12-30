local CONF = os.getenv("DIBS_SUBMIT_CONF") or "/etc/dibs/submit.conf"

local function read_conf(path)
  local f, err = io.open(path, "r")
  if f == nil then
    error("dibs job_submit: cannot read " .. path .. ": " .. tostring(err), 0)
  end
  local conf = {}
  for line in f:lines() do
    local k, v = string.match(line, "^%s*([%w_]+)%s*=%s*(.-)%s*$")
    if k ~= nil then
      conf[k] = v
    end
  end
  f:close()
  return conf
end

local CONFIG = read_conf(CONF)

local function setting(key)
  local v = CONFIG[key]
  if v == nil or v == "" then
    error("dibs job_submit: " .. CONF .. " has no " .. key, 0)
  end
  return v
end

local function whole(key)
  local v = setting(key)
  if string.match(v, "^%d+$") == nil then
    error("dibs job_submit: " .. CONF .. " " .. key .. " is not a whole number: " .. v, 0)
  end
  return tonumber(v)
end

local function slurm_time(key)
  local v = setting(key)
  if string.match(v, "^%d+-%d+:%d+:%d+$") == nil and string.match(v, "^%d+:%d+:%d+$") == nil then
    error("dibs job_submit: " .. CONF .. " " .. key .. " is not D-HH:MM:SS or HH:MM:SS: " .. v, 0)
  end
  return v
end

local POOL = whole("pool_gb")
local BOOKING_MAX = slurm_time("booking_max")
local CLAIM_MAX = slurm_time("claim_max")
local SLURM_UID = whole("slurm_uid")
local DASHBOARD_UID = whole("dashboard_uid")
local CLAIM_CAPS = setting("claim_caps")
local MAINT = setting("maintenance")
local HOST = setting("host")
local CLI = CONFIG["cli_name"] or "dibs"
if CLI == "" then
  CLI = "dibs"
end
local PLACEHOLDER_NODE = CONFIG["placeholder_node"] or ""
local CLAIMS_OPEN_MAX = CONFIG["claims_open_max"] ~= nil and whole("claims_open_max") or 0
local ACCEPTED = {}
local ACCEPTED_S = 60
local MAINT_MIN_CLAIM = 5
local MAINT_MARGIN = 120
local HINT = "use " .. CLI .. " claim for GPU memory now, " .. CLI .. " book to reserve it ahead"

local function has(s, needle)
  return s ~= nil and s ~= "" and string.find(s, needle, 1, true) ~= nil
end

local function unset(v)
  return v == nil or v == 0 or v == slurm.NO_VAL
      or (slurm.NO_VAL64 ~= nil and v == slurm.NO_VAL64)
end

local function minutes(s)
  local d, h, m, sec = string.match(s, "^(%d+)-(%d+):(%d+):(%d+)$")
  if d == nil then
    d = 0
    h, m, sec = string.match(s, "^(%d+):(%d+):(%d+)$")
  end
  return tonumber(d) * 1440 + tonumber(h) * 60 + tonumber(m) + math.ceil(tonumber(sec) / 60)
end

local BOOKING_MAX_MIN = minutes(BOOKING_MAX)
local CLAIM_MAX_MIN = minutes(CLAIM_MAX)

local function duration(mins)
  local d = math.floor(mins / 1440)
  local h = math.floor(mins % 1440 / 60)
  local m = math.floor(mins % 60)
  if d > 0 then
    return string.format("%d-%02d:%02d:00", d, h, m)
  end
  return string.format("%02d:%02d:00", h, m)
end

local function claim_cap(uid)
  local f = io.open(CLAIM_CAPS, "r")
  if f == nil then
    return CLAIM_MAX_MIN
  end
  local cap = CLAIM_MAX_MIN
  for line in f:lines() do
    local u, m = string.match(line, "^(%d+) (%d+)$")
    if u ~= nil and tonumber(u) == uid then
      cap = tonumber(m)
      break
    end
  end
  f:close()
  return cap
end

local function when(t)
  return os.date("%Y-%m-%d %H:%M", t)
end

local function plain(text)
  return (string.gsub(string.gsub(text, "\194[\128-\159]", "?"), "%c", "?"))
end

local function maint_windows()
  local wins = {}
  local f = io.open(MAINT, "r")
  if f == nil then
    return wins
  end
  local now = os.time()
  for line in f:lines() do
    local id, s, e, reason = string.match(line, "^(%d+) (%d+) (%d+) (.+)$")
    if id ~= nil and #id <= 12 and #s <= 12 and #e <= 12 and tonumber(e) > now then
      table.insert(wins, {id = tonumber(id), start = tonumber(s), stop = tonumber(e), reason = plain(reason)})
    end
  end
  f:close()
  table.sort(wins, function(a, b) return a.start < b.start end)
  return wins
end

local function window_hit(wins, from, till)
  for _, w in ipairs(wins) do
    if w.start < till and w.stop > from then
      return w
    end
  end
  return nil
end

local function job_start(begin_time)
  local now = os.time()
  if not unset(begin_time) and begin_time > now then
    return begin_time
  end
  return now
end

local function privileged(uid)
  return uid == 0 or uid == SLURM_UID or uid == DASHBOARD_UID
end

local function parse_gres(tres)
  local shards, gpu, bad, rest = nil, false, false, {}
  for tok in string.gmatch(tres or "", "[^,]+") do
    local body = string.gsub(string.lower(tok), "^gres[/:]", "")
    local name, spec = string.match(body, "^([^:]+):?(.*)$")
    if name == "shard" then
      local n = 1
      if spec ~= "" then
        n = tonumber(string.match(spec, "^%d+$") or string.match(spec, ":(%d+)$"))
      end
      if n == nil then
        bad = true
      else
        shards = (shards or 0) + n
      end
    elseif name == "gpu" then
      gpu = true
    else
      table.insert(rest, tok)
    end
  end
  return shards, gpu, bad, rest
end

local function gpu_elsewhere(job_desc)
  for _, f in ipairs({"tres_per_job", "tres_per_socket", "tres_per_task"}) do
    local v = job_desc[f]
    if has(v, "gpu") or has(v, "shard") then
      return true
    end
  end
  return false
end

local function forged(job_desc)
  for _, f in ipairs({"name", "comment"}) do
    local v = job_desc[f]
    if v ~= nil and (string.find(v, "[|%c]") or string.find(v, "\194[\128-\159]")) then
      return "job " .. f .. " must not contain | or control characters"
    end
  end
  return nil
end

local function pending(job_rec)
  return job_rec.job_state ~= nil and job_rec.job_state % 256 == 0
end

local function open_job(job_rec)
  return job_rec.job_state ~= nil and job_rec.job_state % 256 <= 2
end

local function claim_gb(comment)
  local c = comment or ""
  return tonumber(string.match(c, "^gpu:(%d+)$") or string.match(c, "^gpu:(%d+)@%d+$"))
end

local function placed(comment)
  return string.match(comment or "", "^gpu:%d+@") ~= nil
end

local PLACED = "the dashboard picks the card of a claim, use --comment=gpu:N without @, or " .. CLI .. " claim"

local function out_of_pool(n)
  return n < 1 or n > POOL
end

-- slurm.jobs can lag behind the newest submissions, accepted claims count on their own until it lists them
local function open_claims(uid)
  local n, listed, fresh = 0, 0, {}
  for _, t in ipairs(ACCEPTED[uid] or {}) do
    if t > os.time() - ACCEPTED_S then
      table.insert(fresh, t)
    end
  end
  ACCEPTED[uid] = fresh
  for _, job in pairs(slurm.jobs) do
    if job.user_id == uid and has(job.partition, "commons") and claim_gb(job.comment) ~= nil then
      if open_job(job) then
        n = n + 1
      end
      if fresh[1] ~= nil and job.submit_time >= fresh[1] then
        listed = listed + 1
      end
    end
  end
  return n + math.max(0, #fresh - listed)
end

local function claim_count_error(uid)
  if CLAIMS_OPEN_MAX == 0 or privileged(uid) then
    return nil
  end
  local n = open_claims(uid)
  if n < CLAIMS_OPEN_MAX then
    return nil
  end
  return string.format("you have %d open claim%s and %s allows %d per person, more claims give you no larger share, "
    .. "resize one with %s modify ID --gb GB or end one with %s cancel ID", n, n == 1 and "" or "s", HOST, CLAIMS_OPEN_MAX, CLI, CLI)
end

local function placeholder(job_desc)
  local body = string.gsub(job_desc.script or "", "#[^\n]*", "")
  return string.match(body, "^%s*(.-)%s*$") == "exec sleep infinity"
end

local function pick_node(job_desc, held)
  if PLACEHOLDER_NODE == "" then
    return
  end
  if held and placeholder(job_desc) then
    job_desc.req_nodes = PLACEHOLDER_NODE
  elseif job_desc.exc_nodes == nil or job_desc.exc_nodes == "" then
    job_desc.exc_nodes = PLACEHOLDER_NODE
  else
    job_desc.exc_nodes = job_desc.exc_nodes .. "," .. PLACEHOLDER_NODE
  end
end

local function default_part(part_list)
  for name, p in pairs(part_list) do
    if p.flag_default == 1 then
      return name
    end
  end
  return "commons"
end

local function claim_window_error(job_desc)
  local wins = maint_windows()
  local start = job_start(job_desc.begin_time)
  local w = window_hit(wins, start, start + 1)
  if w ~= nil then
    return string.format("%s is down for maintenance from %s until %s: %s, claim after it ends",
      HOST, when(w.start), when(w.stop), w.reason)
  end
  w = window_hit(wins, start, start + job_desc.time_limit * 60 + MAINT_MARGIN)
  if w == nil then
    return nil
  end
  local left = math.floor((w.start - MAINT_MARGIN - start) / 60)
  if left < MAINT_MIN_CLAIM then
    return string.format("%s goes down for maintenance from %s until %s: %s, less than %d minutes remain, claim after it ends",
      HOST, when(w.start), when(w.stop), w.reason, MAINT_MIN_CLAIM)
  end
  job_desc.time_limit = left
  slurm.log_user(string.format("%s goes down for maintenance from %s until %s: %s, --time cut to %s so the claim ends before it",
    HOST, when(w.start), when(w.stop), w.reason, duration(left)))
  return nil
end

-- nil if ok, else the message for the user
local function commons_error(job_desc, uid)
  if placed(job_desc.comment) and not privileged(uid) then
    return PLACED
  end
  if gpu_elsewhere(job_desc) then
    return "commons takes no --gpus or GPU --tres-per-*, " .. HINT
  end
  local shards, gpu, bad, rest = parse_gres(job_desc.tres_per_node)
  if gpu then
    return "commons takes no --gres=gpu, " .. HINT
  end
  if bad then
    return "--gres=shard takes a whole number of GB, e.g. --gres=shard:8"
  end
  if shards ~= nil then
    if out_of_pool(shards) then
      return string.format("--gres=shard:%.0f is outside 1 to %d GB", shards, POOL)
    end
    job_desc.tres_per_node = table.concat(rest, ",")
    job_desc.comment = "gpu:" .. shards
    slurm.log_user(string.format("commons: --gres=shard:%d is a claim of %d GB, comment set to gpu:%d",
      shards, shards, shards))
  end
  local n = claim_gb(job_desc.comment)
  if n ~= nil and out_of_pool(n) then
    return string.format("--comment=gpu:%.0f is outside 1 to %d GB", n, POOL)
  end
  if n ~= nil then
    local cap = claim_cap(uid)
    if unset(job_desc.time_limit) then
      job_desc.time_limit = cap
      slurm.log_user("your claims run at most " .. duration(cap) .. " right now, --time set to that")
    elseif job_desc.time_limit > cap then
      job_desc.time_limit = cap
      slurm.log_user("your claims run at most " .. duration(cap) .. " right now, --time cut to that")
    end
    local err = claim_window_error(job_desc)
    if err then
      return err
    end
    if CLAIMS_OPEN_MAX > 0 and not privileged(uid) then
      if job_desc.array_inx ~= nil and job_desc.array_inx ~= "" then
        return "claims take no job arrays, claim each job separately"
      end
      err = claim_count_error(uid)
      if err then
        return err
      end
      table.insert(ACCEPTED[uid], os.time())
    end
  end
  return nil
end

local function reserved_error(job_desc, part)
  if has(part, ",") then
    return "reserved cannot be combined with other partitions"
  end
  if job_desc.array_inx ~= nil and job_desc.array_inx ~= "" then
    return "reserved takes no job arrays, book each job separately"
  end
  if job_desc.het_job_offset ~= nil and job_desc.het_job_offset ~= slurm.NO_VAL then
    return "reserved takes no heterogeneous jobs"
  end
  local shards, gpu, bad = parse_gres(job_desc.tres_per_node)
  if gpu_elsewhere(job_desc) or gpu or bad or shards == nil then
    return string.format("reserved jobs take --gres=shard:N only, N in GB from 1 to %d, or use %s book", POOL, CLI)
  end
  if out_of_pool(shards) then
    return string.format("--gres=shard:%.0f is outside 1 to %d GB", shards, POOL)
  end
  local limit = job_desc.time_limit
  if not unset(limit) and limit > BOOKING_MAX_MIN then
    return "reserved allows --time up to " .. BOOKING_MAX
  end
  return nil
end

local function default_time_notice(job_desc, part_list, part)
  if not unset(job_desc.time_limit) then
    return
  end
  local name = string.match(part, "^[^,]+")
  local p = part_list[name]
  if p == nil or unset(p.default_time) or p.default_time == slurm.INFINITE then
    return
  end
  local now = os.time()
  local start, when = now, "if it starts now"
  if not unset(job_desc.begin_time) and job_desc.begin_time > now then
    start, when = job_desc.begin_time, "if it starts at its --begin time"
  end
  slurm.log_user(string.format("no --time given: the %s default of %s applies, the job is killed at %s %s",
    name, duration(p.default_time), os.date("%Y-%m-%d %H:%M", start + p.default_time * 60), when))
end

local function maintenance_notice(job_desc, part_list, part)
  local limit = job_desc.time_limit
  if unset(limit) then
    local p = part_list[string.match(part, "^[^,]+")]
    limit = p ~= nil and p.default_time or nil
  end
  if unset(limit) or limit == slurm.INFINITE then
    return
  end
  local start = job_start(job_desc.begin_time)
  local w = window_hit(maint_windows(), start, start + limit * 60 + MAINT_MARGIN)
  if w ~= nil then
    slurm.log_user(string.format("this job would run into maintenance %d from %s to %s: %s, Slurm holds it until %s unless --time is shortened",
      w.id, when(w.start), when(w.stop), w.reason, when(w.stop)))
  end
end

function slurm_job_submit(job_desc, part_list, submit_uid)
  local part = job_desc.partition
  if part == nil or part == "" then
    part = default_part(part_list)
  end
  local reserved = has(part, "reserved")
  local err = forged(job_desc)
  if err == nil then
    if reserved then
      err = reserved_error(job_desc, part)
    else
      err = commons_error(job_desc, submit_uid)
    end
  end
  if err then
    slurm.log_user(err)
    return slurm.ERROR
  end
  if reserved then
    job_desc.priority = 0
    job_desc.requeue = 0
    local now = os.time()
    if unset(job_desc.begin_time) or job_desc.begin_time < now then
      job_desc.begin_time = now
    end
  elseif has(part, "commons") then
    job_desc.requeue = claim_gb(job_desc.comment) and 0 or 1
  end
  pick_node(job_desc, reserved or claim_gb(job_desc.comment) ~= nil)
  default_time_notice(job_desc, part_list, part)
  if reserved or claim_gb(job_desc.comment) == nil then
    maintenance_notice(job_desc, part_list, part)
  end
  return slurm.SUCCESS
end

function slurm_job_modify(job_desc, job_rec, part_list, modify_uid)
  local err = forged(job_desc)
  if err then
    slurm.log_user(err)
    return slurm.ERROR
  end
  if privileged(modify_uid) then
    return slurm.SUCCESS
  end
  if has(job_rec.partition, "reserved") or has(job_desc.partition, "reserved") then
    slurm.log_user("bookings change only through the dashboard: " .. CLI .. " cancel ID, then " .. CLI .. " book")
    return slurm.ERROR
  end
  if not pending(job_rec) and (job_desc.comment ~= nil or job_desc.tres_per_node ~= nil) then
    slurm.log_user("comment and gres of a started job are fixed, start a claim with " .. CLI .. " claim")
    return slurm.ERROR
  end
  local tres = job_desc.tres_per_node
  if gpu_elsewhere(job_desc) or has(tres, "gpu") or has(tres, "shard") then
    slurm.log_user("commons jobs take no GPU gres, " .. HINT)
    return slurm.ERROR
  end
  if placed(job_desc.comment) then
    slurm.log_user(PLACED)
    return slurm.ERROR
  end
  local n = claim_gb(job_desc.comment)
  if n ~= nil and out_of_pool(n) then
    slurm.log_user(string.format("--comment=gpu:%.0f is outside 1 to %d GB", n, POOL))
    return slurm.ERROR
  end
  if n ~= nil and claim_gb(job_rec.comment) == nil then
    err = claim_count_error(job_rec.user_id)
    if err then
      slurm.log_user(err)
      return slurm.ERROR
    end
  end
  if n ~= nil or (job_desc.comment == nil and claim_gb(job_rec.comment) ~= nil) then
    local limit = job_desc.time_limit
    if unset(limit) then
      limit = job_rec.time_limit
    end
    local cap = claim_cap(job_rec.user_id)
    if unset(limit) or limit > cap then
      slurm.log_user("your claims allow --time up to " .. duration(cap) .. " right now, claim again when it ends")
      return slurm.ERROR
    end
    if not unset(job_desc.time_limit) and not unset(job_rec.time_limit) and job_desc.time_limit > job_rec.time_limit then
      local start = job_rec.start_time
      if unset(start) then
        start = job_start(job_rec.begin_time)
      end
      local w = window_hit(maint_windows(), start, start + limit * 60 + MAINT_MARGIN)
      if w ~= nil then
        slurm.log_user(string.format("a longer --time would run into maintenance %d from %s until %s: %s, keep it shorter or claim again after it ends",
          w.id, when(w.start), when(w.stop), w.reason))
        return slurm.ERROR
      end
    end
    if job_desc.requeue == 1 then
      slurm.log_user("claims are never requeued, claim again when it ends")
      return slurm.ERROR
    end
    job_desc.requeue = 0
  end
  return slurm.SUCCESS
end
