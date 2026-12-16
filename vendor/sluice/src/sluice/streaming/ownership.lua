-- Both keys share {run_id}. Every write is atomic and epoch fenced.
local stream, meta = KEYS[1], KEYS[2]
local op, epoch = ARGV[1], ARGV[2]
local ttl, capacity = tonumber(ARGV[3]), tonumber(ARGV[4])
local previous = redis.call('HGET', meta, 'writer_epoch')
local closed = redis.call('HGET', meta, 'closed')
local function expire()
    if ttl > 0 then
        redis.call('EXPIRE', stream, ttl)
        redis.call('EXPIRE', meta, ttl)
    end
end
-- Epoch strings are decimal BIGINTs. Do not compare through Lua doubles.
local function greater(a, b)
    return #a > #b or (#a == #b and a > b)
end
if op == 'initialize' then
    if previous == epoch and closed == '0' then return 0 end
    if redis.call('EXISTS', meta) == 1 or redis.call('EXISTS', stream) == 1 then return -1 end
    redis.call('HSET', meta, 'writer_epoch', epoch, 'closed', '0', 'gap', '0', 'published_event_count', '0')
    expire()
    return 0
end
if op == 'seal' then
    if previous and greater(previous, epoch) then return -1 end
    -- A closed stream with its END still present proves an earlier successful seal.
    local tail = redis.call('XREVRANGE', stream, '+', '-', 'COUNT', 1)
    local has_end = false
    if #tail == 1 then
        local fields = tail[1][2]
        for i=1,#fields,2 do
            if fields[i] == 'kind' and fields[i+1] == 'end' then has_end = true end
        end
    end
    local gap = 1
    if closed == '1' and has_end and redis.call('HGET', meta, 'gap') == '0' then gap = 0 end
    redis.call('HSET', meta, 'writer_epoch', epoch, 'closed', '1', 'gap', tostring(gap))
    redis.call('HSETNX', meta, 'published_event_count', '0')
    if not has_end then redis.call('XADD', stream, 'MAXLEN', capacity+1, '*', 'kind', 'end') end
    expire()
    return gap
end
if previous ~= epoch then return -1 end
if op == 'cleanup' then
    if closed ~= '1' then return -1 end
    redis.call('DEL', stream, meta)
    return 0
end
if op == 'end' and closed == '1' then return tonumber(redis.call('HGET', meta, 'gap') or '1') end
-- A heartbeat may overlap END. It must neither report a gap nor extend closed TTL.
if op == 'refresh' and closed == '1' then return 0 end
if closed ~= '0' then return -1 end
if op == 'refresh' then
    expire()
    return 0
end
local count = tonumber(redis.call('HGET', meta, 'published_event_count') or '-1')
if count < 0 or (count > 0 and redis.call('XLEN', stream) == 0) then return -1 end
if op == 'publish' then
    -- Exact MAXLEN, never '~': subscribers rely on it to detect a trimmed cursor.
    redis.call('XADD', stream, 'MAXLEN', capacity, '*', 'kind', 'event', 'event', ARGV[5], 'data', ARGV[6])
    redis.call('HINCRBY', meta, 'published_event_count', 1)
elseif op == 'end' then
    redis.call('XADD', stream, 'MAXLEN', capacity+1, '*', 'kind', 'end')
    redis.call('HSET', meta, 'closed', '1')
else
    return -1
end
expire()
return 0
