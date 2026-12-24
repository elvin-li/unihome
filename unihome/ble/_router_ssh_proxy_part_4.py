# ruff: noqa: E402, F401, F811, F821, F822
from __future__ import annotations

if not globals().get('__load_split_active__'):
    import importlib as _il
    if __package__:
        _pm = _il.import_module(__package__) if 'router_ssh_proxy' == '__init__' else _il.import_module('.router_ssh_proxy', __package__)
        globals().update({k: v for k, v in _pm.__dict__.items() if not k.startswith('__')})

_ROUTER_STREAM_LUA = r'''
local p = require("posix")
local OUT_CAP = 65536
local COALESCE_MS = 80
local BATCH_BYTES = 1360
local DEDUP_TTL_MS = 1200
local DEDUP_URGENT_MS = 1000
local DEDUP_MAX = 512
local allow_macs = {}
local filter_on = false
local dedup = {}
local dedup_n = 0

local has_subsec = false
local now_ms
do
  local ok_cg, s1 = pcall(p.clock_gettime, p.CLOCK_MONOTONIC)
  if ok_cg and s1 ~= nil then
    has_subsec = true
    now_ms = function()
      local a, b = p.clock_gettime(p.CLOCK_MONOTONIC)
      if type(a) == "table" then
        return (a.tv_sec or a.sec or 0) * 1000 + math.floor((a.tv_nsec or a.nsec or 0) / 1000000)
      end
      return (a or 0) * 1000 + math.floor((b or 0) / 1000000)
    end
  else
    local ok_gt, g1 = pcall(p.gettimeofday)
    if ok_gt and g1 ~= nil then
      has_subsec = true
      now_ms = function()
        local a, b = p.gettimeofday()
        if type(a) == "table" then
          return (a.tv_sec or a.sec or 0) * 1000 + math.floor((a.tv_usec or a.usec or 0) / 1000)
        end
        return (a or 0) * 1000 + math.floor((b or 0) / 1000)
      end
    else
      now_ms = function()
        return os.time() * 1000
      end
    end
  end
end

local function dedup_seen(key, ts, ttl)
  if not key then return false end
  local exp = dedup[key]
  if exp and exp > ts and (exp - ts) <= 5000 then
    return true
  end
  if exp == nil then
    if dedup_n >= DEDUP_MAX then
      local fresh = {}
      local n = 0
      for k, v in pairs(dedup) do
        if v > ts and (v - ts) <= 5000 then
          fresh[k] = v
          n = n + 1
        end
      end
      dedup = fresh
      dedup_n = n
      if dedup_n >= DEDUP_MAX then
        dedup = {}
        dedup_n = 0
      end
    end
    dedup_n = dedup_n + 1
  end
  dedup[key] = ts + ttl
  return false
end

local function eq_const(a, b)
  local la, lb = #a, #b
  local diff = (la == lb) and 0 or 1
  local n = (la < lb) and la or lb
  for i = 1, n do
    if a:byte(i) ~= b:byte(i) then
      diff = diff + 1
    end
  end
  return diff == 0 and la == lb
end

local function set_mac_filter(csv)
  allow_macs = {}
  dedup = {}
  dedup_n = 0
  local count = 0
  if csv and #csv > 0 then
    for hex in csv:gmatch("([0-9A-Fa-f]+)") do
      if #hex == 12 then
        local b1 = tonumber(hex:sub(1, 2), 16)
        local b2 = tonumber(hex:sub(3, 4), 16)
        local b3 = tonumber(hex:sub(5, 6), 16)
        local b4 = tonumber(hex:sub(7, 8), 16)
        local b5 = tonumber(hex:sub(9, 10), 16)
        local b6 = tonumber(hex:sub(11, 12), 16)
        if b1 and b2 and b3 and b4 and b5 and b6 then
          allow_macs[string.char(b6, b5, b4, b3, b2, b1)] = true
          count = count + 1
        end
      end
    end
  end
  filter_on = (count > 0)
end

local function ad_has_mesh(buf, pos, ad_len)
  local stop = pos + ad_len - 1
  if stop >= pos + 2 and buf:byte(pos) == 2 and buf:byte(pos + 1) == 0x01 then
    pos = pos + 3
  end
  local mesh = false
  local urgent = false
  while pos <= stop do
    local ln = buf:byte(pos)
    pos = pos + 1
    if not ln or ln == 0 or pos + ln - 1 > stop then break end
    local ad_type = buf:byte(pos)
    if (ad_type == 0x29 or ad_type == 0x2A) and ln >= 2 then
      return true, true
    elseif ad_type == 0x2B and ln >= 2 then
      mesh = true
      if buf:byte(pos + 1) == 0x00 then
        urgent = true
      end
    elseif ad_type == 0x16 and ln >= 3 then
      local lo, hi = buf:byte(pos + 1, pos + 2)
      local u16 = lo + hi * 256
      if u16 == 0x1827 or u16 == 0x1828 then
        mesh = true
      end
    elseif (ad_type == 0x02 or ad_type == 0x03) and ln >= 3 then
      local end_pos = pos + ln - 1
      local idx = pos + 1
      while idx + 1 <= end_pos do
        local lo, hi = buf:byte(idx, idx + 1)
        local u16 = lo + hi * 256
        if u16 == 0x1827 or u16 == 0x1828 then
          mesh = true
          break
        end
        idx = idx + 2
      end
    end
    pos = pos + ln
  end
  return mesh, urgent
end

local function frame_matches_filter(frame, plen)
  if plen == 0 then return true, true, nil end
  if plen < 2 then return (not filter_on), false, nil end
  local end_f = 4 + plen
  local sub = frame:byte(5)
  local num = frame:byte(6)
  if num == 0 then return false, false, nil end
  local matched = not filter_on
  local urgent = false
  local dkey = nil
  if sub == 0x02 then
    local off = 7
    for _ = 1, num do
      if off + 9 > end_f then break end
      local dlen = frame:byte(off + 8)
      local nxt = off + 10 + dlen
      if nxt - 1 > end_f then break end
      local mac6 = frame:sub(off + 2, off + 7)
      local m, u = false, false
      if dlen > 0 then
        m, u = ad_has_mesh(frame, off + 9, dlen)
      end
      if (not filter_on) or allow_macs[mac6] or m then
        matched = true
        if u then urgent = true end
        if num == 1 then
          dkey = frame:sub(off + 1, off + 8 + dlen)
        end
      end
      off = nxt
    end
    return matched, urgent, dkey
  elseif sub == 0x0D then
    local off = 7
    for _ = 1, num do
      if off + 23 > end_f then break end
      local dlen = frame:byte(off + 23)
      local nxt = off + 24 + dlen
      if nxt - 1 > end_f then break end
      local mac6 = frame:sub(off + 3, off + 8)
      local m, u = false, false
      if dlen > 0 then
        m, u = ad_has_mesh(frame, off + 24, dlen)
      end
      if (not filter_on) or allow_macs[mac6] or m then
        matched = true
        if u then urgent = true end
        if num == 1 then
          dkey = frame:sub(off + 2, off + 8) .. frame:sub(off + 23, off + 23 + dlen)
        end
      end
      off = nxt
    end
    return matched, urgent, dkey
  end
  return false, false, nil
end

local function parse_frames(st, chunk, ts)
  st.rx = st.rx .. chunk
  local out = st.out
  while #st.rx >= 4 do
    if st.rx:byte(1) ~= 0x55 or st.rx:byte(2) ~= 0x48 then
      local idx = st.rx:find("UH", 1, true)
      if not idx then
        if st.rx:byte(#st.rx) == 0x55 then st.rx = "U" else st.rx = "" end
        break
      end
      st.rx = st.rx:sub(idx)
      if #st.rx < 4 then break end
    end
    local lo, hi = st.rx:byte(3, 4)
    local plen = lo + hi * 256
    if plen > 1024 then
      st.rx = st.rx:sub(2)
    else
      local total = 4 + plen
      if #st.rx < total then break end
      local frame = st.rx:sub(1, total)
      st.rx = st.rx:sub(total + 1)
      local ok_f, urgent, dkey = frame_matches_filter(frame, plen)
      if ok_f and not dedup_seen(dkey, ts, urgent and DEDUP_URGENT_MS or DEDUP_TTL_MS) then
        if #st.active == 0 and out.len == 0 then
          st.flush_at = ts + COALESCE_MS
        end
        if urgent then
          st.urgent = true
        end
        out.tail = out.tail + 1
        out.parts[out.tail] = frame
        out.len = out.len + total
        while (#st.active + out.len) > OUT_CAP and out.head <= out.tail do
          local dropped = out.parts[out.head]
          out.parts[out.head] = nil
          out.head = out.head + 1
          out.len = out.len - #dropped
        end
        if out.head > out.tail then
          out.head = 1
          out.tail = 0
          out.len = 0
        end
      end
    end
  end
  if #st.rx > 4096 then
    st.rx = st.rx:sub(-2048)
  end
end

local function consume_cmd_lines(in_buf)
  while true do
    local nl = in_buf:find("\n", 1, true)
    if not nl then break end
    local line = in_buf:sub(1, nl - 1):gsub("\r$", "")
    in_buf = in_buf:sub(nl + 1)
    if line:sub(1, 2) == "M " then
      set_mac_filter(line:sub(3))
    end
  end
  return in_buf
end

local function serve_stream(in_fd, out_fd, cli, initial_in_buf)
  p.fcntl(cli, p.F_SETFL, p.O_NONBLOCK)
  p.fcntl(in_fd, p.F_SETFL, p.O_NONBLOCK)
  if out_fd ~= in_fd then
    p.fcntl(out_fd, p.F_SETFL, p.O_NONBLOCK)
  end
  dedup = {}
  dedup_n = 0
  local st = {
    rx = "",
    active = "",
    urgent = false,
    flush_at = 0,
    out = {parts = {}, head = 1, tail = 0, len = 0},
  }
  local in_buf = consume_cmd_lines(initial_in_buf or "")
  local fds
  if in_fd == out_fd then
    fds = {
      [cli] = {events = {IN = true}},
      [in_fd] = {events = {IN = true, OUT = false}},
    }
  else
    fds = {
      [cli] = {events = {IN = true}},
      [in_fd] = {events = {IN = true}},
      [out_fd] = {events = {OUT = false}},
    }
  end

  local cli_closed = false
  while true do
    local out = st.out
    local pending = #st.active + out.len
    local ts = now_ms()
    local due = pending > 0 and (
      #st.active > 0 or st.urgent or cli_closed or (not has_subsec)
      or out.len >= BATCH_BYTES or ts >= st.flush_at or (st.flush_at - ts) > COALESCE_MS
    )
    fds[out_fd].events.OUT = due
    local wait_ms = 1000
    if pending > 0 and not due then
      local rem = st.flush_at - ts
      if rem < 1 then rem = 1 end
      if rem < wait_ms then wait_ms = rem end
    end
    local n = p.poll(fds, wait_ms)
    if n and n > 0 then
      if out_fd ~= in_fd then
        local r1 = fds[out_fd].revents
        if r1 and (r1.ERR or r1.HUP or r1.NVAL) then break end
      end
      local rin = fds[in_fd].revents
      if rin and (rin.HUP or rin.ERR or rin.NVAL) then break end
      if rin and rin.IN then
        local eof_in = false
        while true do
          local d, _e, eno = p.read(in_fd, 4096)
          if not d or #d == 0 then
            if d == "" or (d == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
              eof_in = true
            end
            break
          end
          in_buf = in_buf .. d
          if #in_buf > 262144 then
            in_buf = in_buf:sub(-8192)
          end
        end
        in_buf = consume_cmd_lines(in_buf)
        if eof_in then break end
      end
      local rc = (not cli_closed) and fds[cli] and fds[cli].revents
      if rc and rc.IN then
        local rx_chunks = {}
        local eof = false
        while true do
          local chunk, _e, eno = p.read(cli, 4096)
          if not chunk or #chunk == 0 then
            if chunk == "" or (chunk == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
              eof = true
            end
            break
          end
          rx_chunks[#rx_chunks + 1] = chunk
        end
        if #rx_chunks > 0 then
          parse_frames(st, table.concat(rx_chunks), now_ms())
        end
        if eof then
          cli_closed = true
          fds[cli] = nil
          pcall(p.close, cli)
          if (#st.active + out.len) == 0 then break end
        end
      end
      if not cli_closed and rc and (rc.HUP or rc.ERR or rc.NVAL) then
        cli_closed = true
        fds[cli] = nil
        pcall(p.close, cli)
        if (#st.active + out.len) == 0 then break end
      end
    end
    local pending_now = #st.active + out.len
    if pending_now > 0 then
      local ts2 = now_ms()
      local flush_now = (
        #st.active > 0 or st.urgent or cli_closed or (not has_subsec)
        or out.len >= BATCH_BYTES or ts2 >= st.flush_at or (st.flush_at - ts2) > COALESCE_MS
      )
      if flush_now then
        st.urgent = false
        local write_err = false
        while #st.active > 0 or out.head <= out.tail do
          if #st.active == 0 then
            if out.head == out.tail then
              st.active = out.parts[out.head]
            else
              st.active = table.concat(out.parts, "", out.head, out.tail)
            end
            out.parts = {}
            out.head = 1
            out.tail = 0
            out.len = 0
          end
          local w, _e, eno = p.write(out_fd, st.active)
          if w and w > 0 then
            if w >= #st.active then
              st.active = ""
            else
              st.active = st.active:sub(w + 1)
            end
          elseif eno == p.EAGAIN or eno == p.EINTR then
            break
          else
            write_err = true
            break
          end
        end
        if write_err or (cli_closed and (#st.active + out.len) == 0) then break end
      end
    elseif cli_closed then
      break
    end
  end
  if not cli_closed then
    pcall(p.close, cli)
  end
end

if arg[1] == "--tcp" then
  local port = assert(tonumber(arg[2]))
  local tok_path = assert(arg[3])
  local sp = assert(arg[4])
  local banner = arg[5]
  local allowed_ip = (arg[6] or ""):gsub("^::[fF][fF][fF][fF]:", ""):gsub("%%.*$", "")
  local tf = assert(io.open(tok_path, "rb"))
  local expected_tok = (tf:read("*a") or ""):gsub("[\r\n%s]+$", "")
  tf:close()
  assert(#expected_tok > 0)

  local MAX_PENDING_AUTH = 8
  local AUTH_TIMEOUT_MS = 4000
  local function peer_ip(fd, sa)
    local info = sa
    if type(info) ~= "table" and p.getpeername then
      local ok, res = pcall(p.getpeername, fd)
      if ok and type(res) == "table" then info = res end
    end
    if type(info) == "table" and type(info.addr) == "string" then
      return (info.addr:gsub("^::[fF][fF][fF][fF]:", ""))
    end
    return nil
  end

  local srv = assert(p.socket(p.AF_INET, p.SOCK_STREAM, 0))
  pcall(p.setsockopt, srv, p.SOL_SOCKET, p.SO_REUSEADDR, 1)
  assert(p.bind(srv, {family = p.AF_INET, addr = "0.0.0.0", port = port}))
  assert(p.listen(srv, 8))
  p.fcntl(srv, p.F_SETFL, p.O_NONBLOCK)

  local pending = {}
  local pending_n = 0
  local function drop_pending(fd)
    if pending[fd] then
      pending[fd] = nil
      pending_n = pending_n - 1
      pcall(p.close, fd)
    end
  end

  while true do
    local ts = now_ms()
    local fds = {[srv] = {events = {IN = true}}}
    local wait_ms = 1000
    local expired = {}
    for fd, pst in pairs(pending) do
      local rem = pst.deadline - ts
      if rem <= 0 then
        expired[#expired + 1] = fd
      else
        fds[fd] = {events = {IN = true}}
        if rem < wait_ms then wait_ms = rem end
      end
    end
    for i = 1, #expired do
      drop_pending(expired[i])
    end
    if wait_ms < 1 then wait_ms = 1 end

    local n = p.poll(fds, wait_ms)
    if n and n > 0 then
      local sr = fds[srv] and fds[srv].revents
      if sr and sr.IN then
        while true do
          local peer, sa = p.accept(srv)
          if not peer then break end
          local ok_peer = true
          if #allowed_ip > 0 then
            local pip = peer_ip(peer, sa)
            if not pip or pip ~= allowed_ip then
              ok_peer = false
            end
          end
          if not ok_peer or pending_n >= MAX_PENDING_AUTH then
            pcall(p.close, peer)
          else
            p.fcntl(peer, p.F_SETFL, p.O_NONBLOCK)
            pending[peer] = {buf = "", deadline = now_ms() + AUTH_TIMEOUT_MS}
            pending_n = pending_n + 1
          end
        end
      end

      local authed_peer = nil
      local authed_rest = ""
      local to_drop = {}
      local to_reject = {}
      for fd, pst in pairs(pending) do
        local pr = fds[fd] and fds[fd].revents
        if pr then
          if pr.ERR or pr.HUP or pr.NVAL then
            to_drop[#to_drop + 1] = fd
          elseif pr.IN then
            local d, _e, eno = p.read(fd, 512)
            if not d or #d == 0 then
              if d == "" or (d == nil and eno ~= p.EAGAIN and eno ~= p.EINTR) then
                to_drop[#to_drop + 1] = fd
              end
            else
              pst.buf = pst.buf .. d
              if #pst.buf > 512 then
                to_reject[#to_reject + 1] = fd
              else
                local nl = pst.buf:find("\n", 1, true)
                if nl then
                  local line = pst.buf:sub(1, nl - 1):gsub("\r$", "")
                  local rest = pst.buf:sub(nl + 1)
                  if line:sub(1, 5) == "AUTH " and eq_const(line:sub(6), expected_tok) and authed_peer == nil then
                    authed_peer = fd
                    authed_rest = rest
                  else
                    to_reject[#to_reject + 1] = fd
                  end
                end
              end
            end
          end
        end
      end
      for i = 1, #to_drop do
        drop_pending(to_drop[i])
      end
      for i = 1, #to_reject do
        local fd = to_reject[i]
        pcall(p.write, fd, "ERR AUTH\n")
        drop_pending(fd)
      end
      if authed_peer ~= nil then
        pending[authed_peer] = nil
        pending_n = pending_n - 1
        local cli = p.socket(p.AF_UNIX, p.SOCK_STREAM, 0)
        if not cli or not p.connect(cli, {family = p.AF_UNIX, path = sp}) then
          if cli then pcall(p.close, cli) end
          pcall(p.write, authed_peer, "TAP_NOT_READY\n")
          pcall(p.close, authed_peer)
        else
          set_mac_filter("")
          pcall(p.write, authed_peer, banner and ("TAP_READY " .. banner .. "\n") or "TAP_READY_STREAM\n")
          serve_stream(authed_peer, authed_peer, cli, authed_rest)
          pcall(p.close, authed_peer)
        end
      end
    end
  end
else
  local sp = arg[1]
  local cli = assert(p.socket(p.AF_UNIX, p.SOCK_STREAM, 0))
  assert(p.connect(cli, {family = p.AF_UNIX, path = sp}))
  p.write(1, arg[2] and ("TAP_READY " .. arg[2] .. "\n") or "TAP_READY_STREAM\n")
  if arg[3] and #arg[3] > 0 then
    set_mac_filter(arg[3])
  end
  serve_stream(0, 1, cli, "")
end
'''.strip()
STREAM_VERSION = hashlib.sha256(_ROUTER_STREAM_LUA.encode("utf-8")).hexdigest()[:12]
