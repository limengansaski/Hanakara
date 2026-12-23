-- 演唱者卡：按“当前演唱者”上色（单行 + \t 变色）
--   正在唱的人 = 原色；没在唱的人 = 同色提亮 90%（base）
-- 时间轴做法：
--   1) 每句歌词按 {\-名字} 切成“演员段”，跨度取该段**有字的音节**的起止（忽略静音引导）
--   2) 段与段重叠时，后开始的截断前一段
--   3) 段之间的空隙沿用上一段（卡片不会闪成两个都暗）
-- 用法：先 Apply karaoke template，再跑本宏；重复运行安全。

script_name        = "演唱者卡：按当前演唱者上色"
script_description = "v4.2 把「演唱者」那一行改成单行 + \\t 变色：正在唱的人亮、没在唱的人暗；分段以句中的 {\\-名字} 为准。请在 Apply karaoke template 之后运行。"
script_author      = "DSH"
script_version     = "4.2"

local CARD_STYLE = "演唱者"
local NON_LYRIC_STYLES = {
	[CARD_STYLE] = true,
	["Intro"] = true,
	["标题"] = true,
	["歌手"] = true,
	["专辑"] = true,
	["音乐播放器"] = true,
	["音乐播放器时间"] = true,
	["进度条底"] = true,
	["进度条"] = true,
}
-- 歌词行分轨：同一轨内的行是“接替关系”（同时刻只有一个在唱），
-- 不同轨可以同时唱 → 显示取并集（比如 K1/K2 与 K3/K4 同唱时两个人都亮）
local TRACKS = {
	{ ["K1"] = true, ["K2"] = true, ["K1无翻译"] = true, ["K2无翻译"] = true },
	{ ["K3"] = true, ["K4"] = true, ["K3无翻译"] = true, ["K4无翻译"] = true },
	{ ["和声K1"] = true, ["和声K2"] = true, ["和声"] = true,
	  ["和声K1无翻译"] = true, ["和声K2无翻译"] = true, ["和声无翻译"] = true },
}
local DEFAULT_COLOR = "&H6D41DD&"

local MERGE_GAP    = 4000  -- 同一演员在句内间隔小于这个就并成一段
local LEAD_LOOKAHEAD = 3000 -- 只在下一句 3 秒内就要开口时，才提前显示它的演员
local SWITCH_LEAD  = 0     -- 换人提前量（现在按实际演唱跨度，不提前）
local FADE         = 150   -- 渐变时长（0 = 瞬时换色）
local HANDOFF      = false -- false: 交叉淡化；true: 旧的先暗、新的再亮
local BORD_MAIN    = 4.5
local BORD_GLOW    = 11
local GLOW_BLUR    = 6
local BRIGHT_BORD  = "&HFFFFFF&"
local BASE_BORD    = "&HB6B6B6&"
local BASE_LIGHTEN = 0.0   -- 保留给备用方案：0 = 填充恒为原色（当前即如此）
-- 描边颜色直接取模板里两层的 \3c：overlay = 白、base = 灰
local IDLE_BORD    = "&HB6B6B6&"  -- base 层的 \3c（没在唱）

-- ---------- 小工具 ----------
local function clone(t)
	local c = {}
	for k, v in pairs(t) do c[k] = v end
	return c
end

local function kdata(line)          -- parse_karaoke_data 只对 dialogue 行安全
	local c = clone(line)
	c.class = "dialogue"
	c.comment = false
	return aegisub.parse_karaoke_data(c)
end

local function is_comment(l)
	if l.class == "comment" then return true end
	if l.comment == true then return true end
	return false
end

-- 音节块 → 可见文字（去标签、去假名、去空白）
local function vis_text(chunk)
	local t = (chunk:gsub("{[^}]*}", ""))
	t = t:gsub("｜", "|")
	local main = t:match("^([^|]*)") or t
	main = main:gsub("^[#＃]", "")          -- 高亮续接（#|ざ）不算独立有字音节
	main = main:gsub("^%s+", ""):gsub("%s+$", "")
	main = main:gsub("　", "")
	return main
end

local function ass_to_rgb(c)
	local b = tonumber(c:sub(3, 4), 16) or 0
	local g = tonumber(c:sub(5, 6), 16) or 0
	local r = tonumber(c:sub(7, 8), 16) or 0
	return r, g, b
end

local function rgb_to_ass(r, g, b)
	return string.format("&H%02X%02X%02X&", math.floor(b), math.floor(g), math.floor(r))
end

local function lighten(c, f)
	local r, g, b = ass_to_rgb(c)
	return rgb_to_ass(r + (255 - r) * f, g + (255 - g) * f, b + (255 - b) * f)
end

local function remember_table_body(subs, table_name)
	local marker = 'remember("' .. table_name .. '"'
	for i = 1, #subs do
		local t = subs[i].text
		if type(t) == "string" then
			local st = t:find(marker, 1, true)
			if st then
				local b = t:find("{", st, true)
				if b then
					local depth, j = 0, b
					while j <= #t do
						local ch = t:sub(j, j)
						if ch == "{" then
							depth = depth + 1
						elseif ch == "}" then
							depth = depth - 1
							if depth == 0 then break end
						end
						j = j + 1
					end
					return t:sub(b + 1, j - 1)
				end
			end
		end
	end
	return nil
end

local function color_table_body(subs)
	return remember_table_body(subs, "color_table")
end

local function parse_style_table(subs)
	local body = remember_table_body(subs, "style_table")
	local styles = {}
	if not body then return styles end
	for k in body:gmatch('%[%s*"([^"]-)"%s*%]%s*=%s*true') do
		local name = k:gsub('^%s+', ''):gsub('%s+$', '')
		if name ~= "" then styles[name] = true end
	end
	for k in body:gmatch('([^,=%s%[%]"]+)%s*=%s*true') do
		local name = k:gsub('^%s+', ''):gsub('%s+$', '')
		if name ~= "" then styles[name] = true end
	end
	return styles
end

local function parse_colors(subs)
	local body = color_table_body(subs)
	local colors, n = {}, 0
	if not body then return colors, 0 end
	local function add_color(raw_name, hex)
		local name = raw_name:gsub('^%s+', ''):gsub('%s+$', '')
		if name == "" or colors[name] then return end
		local h = hex:sub(1, 6)
		if #h < 6 then h = h .. string.rep("0", 6 - #h) end
		colors[name] = "&H" .. h:upper() .. "&"
		n = n + 1
	end
	for k, hex in body:gmatch('%[%s*"([^"]-)"%s*%]%s*=%s*"&H(%x+)&"') do
		add_color(k, hex)
	end
	for k, hex in body:gmatch('([^,=%s%[%]"]+)%s*=%s*"&H(%x+)&"') do
		add_color(k, hex)
	end
	return colors, n
end

-- ---------- 时间轴 ----------
local function track_of(style, style_table)
	if not style or style == "" or style == CARD_STYLE or NON_LYRIC_STYLES[style] then
		return nil
	end
	for i, t in ipairs(TRACKS) do
		if t[style] then return i end
	end
	local stripped = style:gsub("无翻译$", "")
	if stripped ~= style then
		for i, t in ipairs(TRACKS) do
			if t[stripped] then return i end
		end
	end
	if style_table and style_table[style] then
		return 1
	end
	return nil
end

local function span_shown(spans, t)
	for _, sp in ipairs(spans) do
		if sp[1] <= t and t < sp[2] then return true end
	end
	return false
end

local function iv_key_at(iv, t)
	for _, r in ipairs(iv) do
		if r.t0 <= t and t < r.t1 then return r.key end
	end
	return ""
end

-- 收集每轨的演员段和可见区间
local function collect_tracks(subs)
	local style_table = parse_style_table(subs)
	local tracks = {}
	for i = 1, #TRACKS do tracks[i] = { runs = {}, spans = {} } end
	for i = 1, #subs do
		local l = subs[i]
		if (l.class == "dialogue" or l.class == "comment")
			and type(l.text) == "string" and l.text:find("\\k", 1, true) and l.effect ~= "fx" then
			local ti = track_of(l.style, style_table)
			if ti then
				local tr = tracks[ti]
				tr.spans[#tr.spans + 1] = { l.start_time, l.end_time }
				local k = kdata(l)
				if k then
					local base, cur, run = 0, "", nil
					for s = 0, #k do
						local syl = k[s]
						if syl then
							local chunk = syl.text or ""
							local a = chunk:match("\\%-([^}]+)")
							if a then
								cur = a
							elseif chunk:find("\\-}", 1, true) then
								cur = ""
							end
							local dur = syl.duration or 0
							local eff = cur
							if eff == "" then eff = l.actor or "" end
							local t0 = l.start_time + base
							local t1 = t0 + dur
							if dur > 0 and eff ~= "" and vis_text(chunk) ~= "" then
								if run and run[3] == eff and (t0 - run[2]) <= MERGE_GAP then
									run[2] = t1
								else
									run = { t0, t1, eff }
									tr.runs[#tr.runs + 1] = run
								end
							end
							base = base + dur
						end
					end
				end
			end
		end
	end
	return tracks
end

-- 同一轨内：先开始的段保留完整跨度，后开始的段起点后移
local function runs_to_iv(runs)
	if #runs == 0 then return {} end
	table.sort(runs, function(x, y) return x[1] < y[1] end)
	local out = {}
	for _, r in ipairs(runs) do
		local t0, t1, a = r[1], r[2], r[3]
		if #out > 0 and t0 < out[#out].t1 then t0 = out[#out].t1 end
		if t1 > t0 then out[#out + 1] = { t0 = t0, t1 = t1, key = a } end
	end
	local iv = {}
	for _, r in ipairs(out) do
		if r.t1 > r.t0 then
			if #iv > 0 and iv[#iv].key == r.key and math.abs(iv[#iv].t1 - r.t0) < 5 then
				iv[#iv].t1 = r.t1
			else
				iv[#iv + 1] = { t0 = r.t0, t1 = r.t1, key = r.key }
			end
		end
	end
	return iv
end

local function build_timeline(subs, t_from, t_to)
	local tracks = collect_tracks(subs)
	local has = false
	for _, tr in ipairs(tracks) do
		tr.iv = runs_to_iv(tr.runs)
		if #tr.iv > 0 then has = true end
	end
	if not has then return {} end

	local cuts = { t_from, t_to }
	for _, tr in ipairs(tracks) do
		for _, r in ipairs(tr.iv) do
			cuts[#cuts + 1] = r.t0
			cuts[#cuts + 1] = r.t1
		end
		for _, sp in ipairs(tr.spans) do
			cuts[#cuts + 1] = sp[1]
			cuts[#cuts + 1] = sp[2]
		end
	end
	table.sort(cuts)
	local uniq = {}
	for _, t in ipairs(cuts) do
		if t > t_from - 1 and t < t_to + 1 and (#uniq == 0 or t > uniq[#uniq]) then
			uniq[#uniq + 1] = t
		end
	end

	local out = {}
	for i = 1, #uniq - 1 do
		local a, b = uniq[i], uniq[i + 1]
		if b > a then
			local mid = (a + b) / 2
			local set, any_shown = {}, false
			for _, tr in ipairs(tracks) do
				if span_shown(tr.spans, mid) then
					any_shown = true
					local key = iv_key_at(tr.iv, mid)
					if key == "" then
						-- 该轨有字幕但这一刻没字在唱：下一段 3s 内用下一段，否则沿用上一段
						local nxt = nil
						for _, r in ipairs(tr.iv) do
							if r.t0 >= mid then nxt = r break end
						end
						if nxt and (nxt.t0 - mid) <= LEAD_LOOKAHEAD then
							key = nxt.key
						else
							local prv = nil
							for _, r in ipairs(tr.iv) do
								if r.t1 <= mid then prv = r end
							end
							if prv then key = prv.key end
						end
					end
					for name in (key or ""):gmatch("([^;]+)") do set[name] = true end
				end
			end
			local names = {}
			for nm in pairs(set) do names[#names + 1] = nm end
			table.sort(names)
			local key = table.concat(names, ";")
			if not any_shown then key = "" end
			if #out > 0 and out[#out].key == key then
				out[#out].t1 = b
			else
				out[#out + 1] = { t0 = a, t1 = b, key = key }
			end
		end
	end
	return out
end

-- ---------- 主逻辑 ----------
local function do_work(subs)
	local colors, ncolor = parse_colors(subs)

	local proto
	for i = 1, #subs do
		if subs[i].class == "dialogue" then proto = subs[i] break end
	end

	local cards = {}
	for i = 1, #subs do
		local l = subs[i]
		if (l.class == "dialogue" or l.class == "comment") and l.style == CARD_STYLE
			and type(l.text) == "string" and l.text:find("\\k", 1, true) and l.text:find("\\-", 1, true) then
			cards[#cards + 1] = l
		end
	end
	if #cards == 0 then
		aegisub.log(0, "找不到「" .. CARD_STYLE .. "」样式里同时含 \\k 和 {\\-名字} 的行\n")
		return
	end
	if not proto then proto = cards[1] end

	local function parse_names(card)
		local names, cur = {}, ""
		local kara = kdata(card)
		if not kara then return names end
		for i = 0, #kara do
			local syl = kara[i]
			if syl then
				local chunk = syl.text or ""
				local a = chunk:match("\\%-([^}]+)")
				if a then cur = a end
				local txt = (chunk:gsub("{[^}]*}", ""))
				if cur ~= "" and txt:find("%S") then
					names[#names + 1] = { actor = cur, text = txt }
				elseif cur ~= "" and txt ~= "" and #names > 0 then
					names[#names].text = names[#names].text .. txt
				end
			end
		end
		return names
	end

	local t_min, t_max = math.huge, -math.huge
	for _, c in ipairs(cards) do
		if c.start_time < t_min then t_min = c.start_time end
		if c.end_time > t_max then t_max = c.end_time end
	end
	local iv = build_timeline(subs, t_min, t_max)
	if #iv == 0 then
		aegisub.log(0, "没有找到带 \\k 的歌词行，无法判断谁在唱\n")
		return
	end

	-- 删掉上一轮 / KTV 生成的卡片行（保留注释源行）
	local del = {}
	for i = 1, #subs do
		local l = subs[i]
		if l.style == CARD_STYLE and (l.class == "dialogue" or l.class == "comment")
			and not is_comment(l) then del[#del + 1] = i end
	end
	for i = #del, 1, -1 do subs.delete(del[i]) end

	local function color_of(actor, bright)
		local c = colors[actor] or DEFAULT_COLOR
		if bright then return c end
		return lighten(c, BASE_LIGHTEN)
	end

	local function is_active(key, actor)
		local active = {}
		for a in (key or ""):gmatch("([^;]+)") do active[a] = true end
		for a in actor:gmatch("([^;]+)") do
			if active[a] then return true end
		end
		return false
	end

	local total_tags = 0
	for _, card in ipairs(cards) do
		local names = parse_names(card)
		if #names > 0 then
			local start_idx = 1
			for i = 1, #iv do
				if iv[i].t1 <= card.start_time then start_idx = i + 1 end
			end
			if start_idx > #iv then start_idx = #iv end

			for _, mode in ipairs({ "main", "glow" }) do
				local body = ""
				for _, n in ipairs(names) do
					local b0 = is_active(iv[start_idx].key, n.actor)

					-- 1) 先算这个名字的换色链（只在状态变化处记一个点）
					local chain, prev, last_end = {}, b0, -1
					for i = start_idx + 1, #iv do
						local r = iv[i]
						if r.t0 > card.end_time then break end
						local bright = is_active(r.key, n.actor)
						if bright ~= prev then
							local s_at = r.t0 - SWITCH_LEAD - card.start_time
							local a0, b0w
							if FADE <= 0 then
								a0 = s_at
								b0w = s_at + 1
							elseif bright then
								b0w = s_at
								a0 = s_at - FADE
							elseif HANDOFF then
								b0w = s_at - FADE
								a0 = s_at - 2 * FADE
							else
								b0w = s_at
								a0 = s_at - FADE
							end
							if a0 < 0 then a0 = 0 end
							if a0 < last_end + 1 then a0 = last_end + 1 end
							if b0w < a0 + 1 then b0w = a0 + 1 end
							if b0w > 0 then
								chain[#chain + 1] = { math.floor(a0), math.floor(b0w), bright }
								last_end = b0w
								total_tags = total_tags + 1
							end
							prev = bright
						end
					end

					-- 2) 生成一个颜色块；force = true 表示恒定亮色（中间名字用）
					local function blk(text, force)
						if text == "" then return "" end
						local function pick(br)
							-- 填充恒定用歌手原色；只有描边在“白（唱）/ 灰（不唱）”之间切换
							local col = color_of(n.actor, BASE_LIGHTEN)
							local bd
							if mode == "glow" then
								bd = col
							elseif br then
								bd = BRIGHT_BORD   -- overlay 层的 \3c：白（在唱）
							else
								bd = IDLE_BORD     -- base 层的 \3c：灰（没在唱）
							end
							return col, bd
						end
						local col, bd = pick(force and true or b0)
						local tags = ""
						if not force then
							for _, t in ipairs(chain) do
								local c2, d2 = pick(t[3])
								tags = tags .. string.format("\\t(%d,%d,\\1c%s\\3c%s)", t[1], t[2], c2, d2)
							end
						end
						return "{\\1c" .. col .. "\\3c" .. bd .. tags .. "}" .. text
					end

					-- 整段一个颜色块（首尾符号与文字一起亮/暗）
					body = body .. blk(n.text, false)
				end

				local l = clone(proto)
				l.class = "dialogue"
				l.comment = false
				l.start_time = card.start_time
				l.end_time = card.end_time
				l.style = CARD_STYLE
				l.actor = ""
				l.effect = "singer_card"
				l.margin_l, l.margin_r, l.margin_t, l.margin_b = 0, 0, 0, 0
				if mode == "main" then
					l.layer = 1
					l.text = string.format("{\\fad(200,200)\\bord%s\\shad2.5\\4c&H333333&}",
						tostring(BORD_MAIN)) .. body
				else
					l.layer = 0
					l.text = string.format("{\\fad(200,200)\\bord%d\\blur%d\\shad0}",
						BORD_GLOW, GLOW_BLUR) .. body
				end
				subs.append(l)
			end
		end
	end

	aegisub.set_undo_point("演唱者卡上色")
	local duets, preview = 0, ""
	for i, r in ipairs(iv) do
		if (r.key or ""):find(";") then duets = duets + 1 end
		if i <= 8 then
			preview = preview .. string.format("%.1f-%.1f[%s] ",
				r.t0 / 1000, r.t1 / 1000, (r.key == "") and "无人" or r.key)
		end
	end
	local sample = ""
	for _, n in ipairs(parse_names(cards[1])) do
		sample = sample .. string.format("%s=%s ", n.actor, colors[n.actor] or "(缺)")
	end
	aegisub.log(0, string.format(
		"演唱者卡：配色表 %d 项 / %d 张卡 / %d 个时间段（双人段 %d）/ %d 个 \\t 变色点\n" ..
		"  颜色：%s\n  前 8 段：%s\n",
		ncolor, #cards, #iv, duets, total_tags, sample, preview))
end

function singer_card(subs, sel)
	local ok, err = pcall(do_work, subs)
	if not ok then
		aegisub.log(0, "演唱者卡出错：" .. tostring(err) .. "\n")
		if debug and debug.traceback then
			aegisub.log(0, debug.traceback() .. "\n")
		end
	end
end

aegisub.register_macro(script_name, script_description, singer_card)
