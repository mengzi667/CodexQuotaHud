(() => {
  const byId = id => document.getElementById(id);
  const put = (id, text) => { byId(id).textContent = text; };
  const root = byId("codex-quota-charts");
  const launcher = root.querySelector(".cq-launcher");
  const panel = byId("cq-panel");
  const params = new URL(location.href).searchParams;
  const layout = params.get("layout") ?? "combined";
  const slidingPopup = layout === "popup" && params.get("slide") === "1";
  const popupSurface = root.querySelector(".cq-window");
  const cardList = byId("card-list");
  const cardDetails = cardList.closest("details");
  const reserveCardSpace = slidingPopup && CSS.supports("interpolate-size: allow-keywords")
    && CSS.supports("selector(details::details-content)");
  root.dataset.layout = layout;
  if (layout === "popup") panel.hidden = false;
  if (slidingPopup) document.documentElement.dataset.popupSlide = "";

  const plot = byId("quota-plot");
  const yLabels = root.querySelectorAll(".cq-ylabels > span");
  const plotHover = byId("plot-hover");
  const hoverMark = byId("plot-hover-mark");
  const trend = byId("quota-trend");
  const proRow = byId("pro-quota-row");
  const proLeftWrap = byId("pro-left-wrap");
  const proForecastCol = byId("pro-forecast-col");
  const plusRow = byId("plus-quota-row");
  const plusForecastCol = byId("plus-forecast-col");
  const tileWeekly = byId("tile-weekly");
  const tileFive = byId("tile-five");
  const fiveHourToggle = byId("show-five-hour");
  const dayCaption = byId("day-caption");

  const zone = "Asia/Shanghai";
  const hourStamp = new Intl.DateTimeFormat("zh-CN", {
    timeZone: zone, weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const dates = new Intl.DateTimeFormat("zh-CN", { timeZone: zone, month: "2-digit", day: "2-digit" });
  const clock = new Intl.DateTimeFormat("zh-CN", { timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const cardStamp = new Intl.DateTimeFormat("zh-CN", {
    timeZone: zone, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const tokenCount = new Intl.NumberFormat("zh-CN", {
    notation: "compact", maximumFractionDigits: 1, maximumSignificantDigits: 4,
    roundingPriority: "lessPrecision", useGrouping: false,
  });

  let snapshot = {};
  let activeDate = null;
  let bridge = null;
  let accountDays = "";
  let cardSnapshot = "";
  let reportedHeight = 0;
  let reportedMaskHeight = 0;
  let observedWidth = 0;
  let popupRevision = 0;
  let plotGeometry = null;
  let hoverPointer = null;
  let chartWindow = "weekly";
  let dualVisible = false;
  const weekSeconds = 7 * 24 * 3600;
  const samplingGap = 15 * 60;

  function format(value) {
    return value == null ? "待同步" : tokenCount.format(value);
  }

  const timeText = stamp => stamp == null ? "—" : hourStamp.format(stamp * 1000);
  const dateText = stamp => dates.format(stamp * 1000);
  const pct = amount => Number(amount.toFixed(1)) + "%";

  function resetText(reset) {
    return reset == null ? "—" : cardStamp.format(reset * 1000);
  }

  function formatRate(estimate) {
    const hourly = estimate?.rate_per_hour;
    if (!Number.isFinite(hourly)) return null;
    const prefix = estimate.using_last_rate ? "上次速率 " : "速率 ";
    return prefix + Number(hourly.toFixed(hourly < 1 ? 2 : 1)) + "%/h";
  }

  function setResetTime(id, label, reset) {
    const time = byId(id);
    time.textContent = resetText(reset);
    if (reset == null) {
      time.removeAttribute("datetime");
      time.removeAttribute("aria-label");
    } else {
      time.dateTime = new Date(reset * 1000).toISOString();
      time.setAttribute("aria-label", label + "重置时间 " + time.textContent);
    }
  }

  function resize() {
    if (layout !== "popup" || !bridge) return;
    const surfaceHeight = popupSurface.getBoundingClientRect().height;
    let height = surfaceHeight;
    let maskHeight = 0;
    if (reserveCardSpace) {
      const visibleCardHeight = parseFloat(getComputedStyle(cardDetails, "::details-content").blockSize);
      height += cardList.getBoundingClientRect().height - visibleCardHeight;
      if (!cardDetails.open && visibleCardHeight === 0) maskHeight = Math.ceil(surfaceHeight);
    }
    // Avoid rounding a subpixel difference in the CSS transition into a native resize.
    height = Math.ceil(Math.round(height * 64) / 64);
    if (height !== reportedHeight) {
      reportedHeight = height;
      bridge.resize(height);
    }
    reportPopupMask(maskHeight);
  }

  function reportPopupMask(height) {
    if (!reserveCardSpace || !bridge || height === reportedMaskHeight) return;
    reportedMaskHeight = height;
    bridge.setPopupMaskHeight(height);
  }

  function setExpanded(expanded) {
    launcher.setAttribute("aria-expanded", String(expanded));
    panel.hidden = !expanded;
    renderPlot();
    resize();
  }

  if (slidingPopup) {
    window.hudPreparePopup = revision => {
      let previousSize;
      let framesLeft = 8;
      const measure = () => {
        const { width, height } = popupSurface.getBoundingClientRect();
        const size = width + "x" + height;
        if (size === previousSize || --framesLeft === 0) {
          resize();
          bridge?.popupSlideReady(revision);
        } else {
          previousSize = size;
          requestAnimationFrame(measure);
        }
      };
      requestAnimationFrame(measure);
    };
    window.hudSetPopupOpen = (open, revision, animate = true) => {
      popupRevision = revision;
      root.toggleAttribute("data-popup-animate", animate);
      root.dataset.popupResting = "false";
      root.dataset.popupOpen = String(open);
      // Flush the style change so the active CSS transition can be observed.
      const transform = getComputedStyle(popupSurface).transform;
      const motion = popupSurface.getAnimations().find(animation => animation.transitionProperty === "transform");
      const finished = () => {
        if (revision !== popupRevision) return;
        root.dataset.popupResting = String(open);
        if (!open) root.scrollTop = 0;
        bridge?.popupSlideFinished(open, revision);
      };
      if (animate && motion && transform !== "none") motion.finished.then(finished, () => {});
      else finished();
    };
  }

  window.hudSetAppearance = ({ dark, popupBackground }) => {
    document.documentElement.dataset.hostTheme = dark ? "dark" : "light";
    if (popupBackground) document.documentElement.style.setProperty("--cq-popup-background", popupBackground);
  };

  launcher.addEventListener("click", () => setExpanded(panel.hidden));
  cardDetails.querySelector("summary").addEventListener("click", () => {
    if (!cardDetails.open) reportPopupMask(0);
  });
  cardDetails.addEventListener("toggle", () => {
    cardList.inert = !cardDetails.open;
    resize();
  });
  byId("close-popup").addEventListener("click", () => {
    if (layout === "popup") bridge?.closePopup();
    else setExpanded(false);
  });
  root.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    if (layout === "popup") bridge?.closePopup();
    else if (!panel.hidden) {
      setExpanded(false);
      launcher.focus();
    }
  });

  function updateDayCaption(days) {
    const latest = days.at(-1);
    const selected = days.find(([day]) => day === activeDate) ?? latest;
    if (selected && latest && selected[0] !== latest[0]) {
      dayCaption.hidden = false;
      dayCaption.textContent = selected[0].slice(5) + " · " + format(selected[1]);
    } else {
      dayCaption.hidden = true;
      dayCaption.textContent = "";
    }
  }

  function renderDays(days) {
    const encoded = JSON.stringify(days);
    if (encoded === accountDays) return;
    accountDays = encoded;
    const container = byId("daily-bars");
    container.replaceChildren();
    const maximum = Math.max(1, ...days.map(([, value]) => value ?? 0));
    const selected = days.find(([day]) => day === activeDate) ?? days.at(-1);
    if (selected) activeDate = selected[0];
    updateDayCaption(days);
    for (const [day, value] of days) {
      const button = document.createElement("button");
      button.type = "button";
      const exactCount = value == null ? "待同步" : value.toLocaleString("zh-CN") + " Token";
      button.setAttribute("aria-label", day + " " + exactCount);
      button.title = exactCount;
      button.setAttribute("aria-pressed", String(day === activeDate));
      button.classList.toggle("cq-missing", value == null);
      button.style.setProperty("--bar", value == null ? .10 : Math.max(.06, value / maximum));
      const track = document.createElement("span");
      track.className = "cq-bar-track";
      const amount = document.createElement("span");
      amount.className = "cq-bar-value";
      amount.textContent = value == null ? "—" : format(value);
      const fill = document.createElement("span");
      fill.className = "cq-bar-fill";
      track.append(amount, fill);
      const label = document.createElement("small");
      label.textContent = day.slice(-2);
      button.append(track, label);
      button.addEventListener("click", () => {
        activeDate = day;
        for (const sibling of container.children) sibling.setAttribute("aria-pressed", String(sibling === button));
        updateDayCaption(days);
      });
      container.append(button);
    }
  }

  function renderTokens(data) {
    for (const [id, value] of [["today-total", data.today], ["account-total", data.total]]) {
      const field = byId(id);
      field.textContent = format(value);
      field.classList.toggle("cq-unsynced", value == null);
    }
    renderDays(data.days ?? []);
  }

  function renderCards([count, deadlines] = [null, null]) {
    const encoded = JSON.stringify([count, deadlines]);
    if (encoded === cardSnapshot) return;
    cardSnapshot = encoded;
    put("card-count", count ?? "—");
    put("card-expiry", deadlines?.length ? "· 最早 " + cardStamp.format(deadlines[0] * 1000) + " 到期"
      : count === 0 ? "· 暂无可用重置卡" : count == null ? "· 等待同步" : "· 到期时间待同步");
    cardList.replaceChildren();
    for (const deadline of deadlines ?? []) {
      const item = document.createElement("li");
      const title = document.createElement("span");
      title.textContent = "额度重置";
      const time = document.createElement("time");
      time.dateTime = new Date(deadline * 1000).toISOString();
      time.textContent = cardStamp.format(deadline * 1000) + " 到期";
      item.append(title, time);
      cardList.append(item);
    }
    if (count && (deadlines?.length ?? 0) < count) {
      const item = document.createElement("li");
      item.textContent = "部分到期时间待同步";
      cardList.append(item);
    }
  }

  function attrs(id, data) {
    const element = byId(id);
    for (const [key, value] of Object.entries(data)) element.setAttribute(key, value);
  }

  function findPlotHit(x, tracks) {
    let edgeHit = null;
    let edgeDistance = 4;
    for (const { nodes, forecast } of tracks) {
      const first = nodes[0];
      const last = nodes.at(-1);
      if (x > first.x && x < last.x) {
        const index = nodes.findIndex(node => node.x >= x);
        const from = nodes[index - 1];
        const to = nodes[index];
        const fraction = (x - from.x) / (to.x - from.x);
        const at = { x, y: from.y + fraction * (to.y - from.y) };
        return { from, to, fraction, at, forecast };
      }
      const edge = x <= first.x ? first : last;
      const distance = Math.abs(x - edge.x);
      if (distance < edgeDistance) {
        edgeDistance = distance;
        edgeHit = { from: edge, to: edge, fraction: 0, at: edge, forecast };
      }
    }
    return edgeHit;
  }

  function renderPlotHover() {
    const bounds = plot.getBoundingClientRect();
    const x = hoverPointer?.clientX - bounds.left;
    const y = hoverPointer?.clientY - bounds.top;
    const inside = x >= 0 && x <= bounds.width && y >= 0 && y <= bounds.height;
    const hit = inside && plotGeometry && x >= plotGeometry.left - 4
      ? findPlotHit(Math.max(x, plotGeometry.left), plotGeometry.tracks) : null;
    plotHover.hidden = !hit;
    hoverMark.toggleAttribute("hidden", !hit);
    if (!hit) return;

    const { from, to, fraction, at, forecast } = hit;
    const sample = fraction <= .5 ? from : to;
    const gap = !forecast && to.stamp - from.stamp > samplingGap && Math.hypot(at.x - sample.x, at.y - sample.y) > 3;
    const anchor = gap || forecast ? at : sample;
    const kind = forecast ? "forecast" : gap ? "gap" : "observed";
    plotHover.dataset.kind = kind;
    hoverMark.dataset.kind = kind;
    if (forecast) {
      const hoverStamp = from.stamp + fraction * (to.stamp - from.stamp);
      const hoverBalance = pct(from.balance + fraction * (to.balance - from.balance));
      const { quota, estimate } = selectedTrend();
      const emptyAt = estimate?.empty_at;
      const hypothetical = Number.isFinite(emptyAt) && quota && emptyAt > quota.reset_at
        ? "\n无重置推算 " + resetText(emptyAt) + " 耗尽" : "";
      put("plot-hover-title", "预测 · " + resetText(hoverStamp));
      put("plot-hover-value", hoverBalance + hypothetical);
    } else if (gap) {
      put("plot-hover-title", "采样间隔");
      put("plot-hover-value", `${resetText(from.stamp)} · ${pct(from.balance)}\n${resetText(to.stamp)} · ${pct(to.balance)}`);
    } else {
      const timestamp = sample.latest ? snapshot.quota_at : sample.stamp;
      put("plot-hover-title", (sample.latest ? "最近额度" : "实测") + (timestamp == null ? "" : " · " + resetText(timestamp)));
      put("plot-hover-value", pct(sample.balance));
    }
    attrs("plot-hover-guide", { x1: anchor.x, x2: anchor.x, y1: 6, y2: plotGeometry.height - 6 });
    attrs("plot-hover-dot", { cx: anchor.x, cy: anchor.y });
    const left = anchor.x + 12 + plotHover.offsetWidth <= plotGeometry.width ? anchor.x + 12 : anchor.x - 12 - plotHover.offsetWidth;
    plotHover.style.left = Math.max(0, left) + "px";
    plotHover.style.top = Math.max(0, anchor.y - plotHover.offsetHeight - 7) + "px";
  }

  plot.addEventListener("pointermove", event => {
    hoverPointer = event;
    renderPlotHover();
  });
  plot.addEventListener("pointerleave", () => {
    hoverPointer = null;
    renderPlotHover();
  });

  function renderAxisLabels(width, height, plotTop, points) {
    const labels = [];
    for (const [id, stamp, x] of points) {
      const label = byId(id);
      const tick = byId(id + "-tick");
      const hidden = stamp == null;
      label.hidden = hidden;
      tick.toggleAttribute("hidden", hidden);
      if (hidden) continue;
      label.dateTime = new Date(stamp * 1000).toISOString();
      label.firstElementChild.textContent = dateText(stamp);
      label.lastElementChild.textContent = clock.format(stamp * 1000);
      const size = label.getBoundingClientRect().width;
      const left = Math.max(0, Math.min(x - size / 2, width - size));
      attrs(id + "-tick", { x1: x, x2: x, y1: id === "axis-start" ? height - 6 : plotTop, y2: height - 2 });
      labels.push({ label, x, size, left });
    }
    labels.sort((a, b) => a.x - b.x);
    const gap = 6;
    let end = -gap;
    for (const label of labels) {
      label.left = Math.max(label.left, end + gap);
      end = label.left + label.size;
    }
    let limit = width + gap;
    for (const { label, left, size } of labels.reverse()) {
      const position = Math.min(left, limit - gap - size);
      label.style.left = position + "px";
      limit = position;
    }
  }

  function renderPlot() {
    const { quota, plot_start: start, estimate, points, window_seconds: windowSeconds = weekSeconds } = selectedTrend();
    const { now } = snapshot;
    const height = plot.clientHeight;
    if (!quota || !plot.clientWidth || !height) {
      plotGeometry = null;
      renderPlotHover();
      return;
    }
    const reset = quota.reset_at;
    const windowStart = reset - windowSeconds;
    const current = Math.max(windowStart, Math.min(now, reset));
    const visibleStart = Math.max(start, windowStart);
    const samples = (points ?? []).filter(([stamp]) => stamp >= windowStart && stamp <= current);
    const observed = samples.filter(([stamp]) => stamp >= visibleStart);
    const beforeStart = samples.findLast(([stamp]) => stamp < visibleStart);
    const balanceTolerance = 1 + 100 * Number.EPSILON;
    const canJoin = ([from, fromBalance], [to, toBalance]) =>
      to - from <= samplingGap || Math.abs(toBalance - fromBalance) <= balanceTolerance;
    const first = observed[0];
    const crossesStart = beforeStart && first && first[0] > visibleStart && canJoin(beforeStart, first);
    if (crossesStart) {
      const fraction = (visibleStart - beforeStart[0]) / (first[0] - beforeStart[0]);
      observed.unshift([visibleStart, beforeStart[1] + fraction * (first[1] - beforeStart[1])]);
    }
    const empty = estimate?.empty_at;
    const inRange = Number.isFinite(empty) && start <= empty && empty <= reset;
    const early = inRange && empty < reset;
    const endpoint = early ? empty : reset;
    const boundary = early ? 0 : estimate?.at_reset ?? quota.remaining;
    const balances = [quota.remaining, ...observed.map(([, value]) => value)];
    if (estimate) balances.push(boundary);
    if (inRange) balances.push(0);
    const lower = Math.max(0, Math.floor((Math.min(...balances) - 3) / 10) * 10);
    const upper = Math.min(100, Math.ceil((Math.max(...balances) + 3) / 10) * 10);
    const tickStep = (upper - lower) / (yLabels.length - 1);
    const ticks = Array.from(yLabels, (_, index) => upper - index * tickStep);
    ticks.forEach((value, index) => { yLabels[index].textContent = pct(value); });
    const width = plot.clientWidth;
    const leftInset = 6;
    const rightInset = 18;
    const pixelsPerSecond = (width - leftInset - rightInset) / (reset - start);
    const x = stamp => leftInset + (stamp - start) * pixelsPerSecond;
    const y = value => 6 + (upper - value) / (upper - lower) * (height - 12);
    const point = ([stamp, value]) => x(stamp) + "," + y(value);
    const segments = [];
    for (const sample of observed) {
      const segment = segments.at(-1);
      const previous = segment?.at(-1);
      if (!previous || !canJoin(previous, sample)) {
        segments.push([sample]);
      } else {
        segment.push(sample);
      }
    }
    const lastSegment = segments.at(-1);
    const latest = [current, quota.remaining];
    if (lastSegment && current - lastSegment.at(-1)[0] <= samplingGap) lastSegment.push(latest);
    else segments.push([latest]);
    const trace = segment => "M" + segment.map(point).join("L");
    const gridPath = values => values.map(value => "M" + x(start) + "," + y(value) + "H" + x(reset)).join("");
    attrs("plot-grid", { d: gridPath(ticks) });
    attrs("plot-observed", { d: segments.map(segment => trace(segment) + (segment.length === 1 ? "h0" : "")).join("") });
    attrs("plot-area", { d: segments.filter(segment => segment.length > 1).map(segment =>
      trace(segment) + "L" + x(segment.at(-1)[0]) + "," + y(lower) + "H" + x(segment[0][0]) + "Z").join("") });
    attrs("now-halo", { cx: x(current), cy: y(quota.remaining) });
    attrs("now-dot", { cx: x(current), cy: y(quota.remaining) });
    attrs("plot-forecast", { d: estimate ? "M" + point([current, quota.remaining]) + "L" + point([endpoint, boundary]) : "" });
    attrs("reset-dot", {
      cx: x(reset),
      cy: estimate ? y(boundary) : height - 6,
      r: early ? 2.4 : 3,
    });
    byId("exhaustion-dot").toggleAttribute("hidden", !inRange);
    if (inRange) attrs("exhaustion-dot", { cx: x(empty), cy: y(0), r: empty === reset ? 2 : 3 });
    byId("forecast-key").hidden = !estimate;
    if (estimate?.basis_seconds) {
      const span = estimate.basis_seconds < 3600 ? Math.round(estimate.basis_seconds / 60) + " 分钟"
        : Math.round(estimate.basis_seconds / 360) / 10 + " 小时";
      const description = estimate.idle_seconds ? span + " · 含空闲"
        : estimate.using_last_rate && !estimate.uses_long_window ? "按上次速率" : "近 " + span + "估算";
      put("forecast-span", description);
    } else {
      put("forecast-span", "预计");
    }
    const distinctDeadline = inRange && empty !== reset;
    renderAxisLabels(width, height, y(upper), [["axis-start", start, x(start)], ["axis-reset", reset, x(reset)],
      ["axis-exhaustion", distinctDeadline ? empty : null, distinctDeadline ? x(empty) : 0]]);
    const locate = sample => {
      const [stamp, balance] = sample;
      return { stamp, balance, x: x(stamp), y: y(balance), latest: sample === latest };
    };
    const tracks = segments.map((segment, index) => {
      // Hover across the clipped edge still uses the actual sampled endpoints.
      const samples = crossesStart && index === 0 ? [beforeStart, ...segment.slice(1)] : segment;
      return { nodes: samples.map(locate), forecast: false };
    });
    if (estimate && endpoint > current) tracks.push({ nodes: [locate(latest), locate([endpoint, boundary])], forecast: true });
    plotGeometry = { width, height, left: x(visibleStart), tracks };
    if (hoverPointer) renderPlotHover();
  }

  function quotaAvailable(quota) {
    return quota != null && snapshot.now < quota.reset_at;
  }

  function forecastState(data) {
    const quota = data?.quota;
    const estimate = data?.estimate;
    const available = quotaAvailable(quota);
    const knownEstimate = available ? estimate : null;
    const deadline = knownEstimate && Number.isFinite(estimate.empty_at) ? estimate.empty_at : null;
    const early = deadline != null && deadline < quota.reset_at;
    return { available, knownEstimate, deadline, early, color: early ? "early" : knownEstimate ? "through" : "waiting" };
  }

  function renderRing(ringId, fillId, balanceId, label, quota) {
    const ring = byId(ringId);
    const remaining = quota?.remaining ?? 0;
    put(balanceId, quota ? String(Number(quota.remaining.toFixed(1))) : "—");
    attrs(fillId, { "stroke-dasharray": remaining + " 100" });
    byId(fillId).toggleAttribute("hidden", remaining <= 0);
    ring.title = quota ? label + " " + pct(quota.remaining) : "";
  }

  function renderCompactLauncher({ quota, estimate }) {
    const { available, knownEstimate, early, color } = forecastState(snapshot);
    root.dataset.forecast = color;
    put("compact-quota", available ? pct(quota.remaining) : "—");
    put("compact-reset", resetText(quota?.reset_at));
    byId("compact-forecast").hidden = !knownEstimate;
    put("compact-forecast", early && quota.remaining !== 0 ? "预计 " + timeText(estimate.empty_at) + " 用完"
      : knownEstimate && !early ? "预计可撑到重置" : knownEstimate ? "本周额度已耗尽" : "");
  }

  function selectWindow(windowName) {
    if (chartWindow === windowName) return;
    chartWindow = windowName;
    hoverPointer = null;
    renderPlotHover();
  }

  function renderWindowOptions() {
    const fiveHour = snapshot.five_hour;
    const shortQuota = fiveHour?.quota;
    const weeklyAvailable = quotaAvailable(snapshot.quota);
    fiveHourToggle.checked = !!shortQuota && snapshot.show_five_hour !== false;
    const shortVisible = fiveHourToggle.checked && quotaAvailable(shortQuota) && snapshot.now >= fiveHour.plot_start;
    dualVisible = shortVisible && weeklyAvailable;

    byId("five-hour-toggle").hidden = !shortQuota;
    proRow.hidden = dualVisible;
    plusRow.hidden = !dualVisible;

    if (!shortVisible) selectWindow("weekly");
    else if (!weeklyAvailable) selectWindow("five-hour");

    const weeklyState = forecastState(snapshot);
    const shortState = forecastState(fiveHour);

    if (dualVisible) {
      put("weekly-label", "周额度");
      tileWeekly.dataset.tileWarn = String(weeklyState.early);
      tileFive.dataset.tileWarn = String(shortState.early);
      renderRing("plus-weekly-ring", "plus-weekly-ring-fill", "plus-weekly-balance", "周额度", snapshot.quota);
      setResetTime("plus-weekly-reset", "周额度", snapshot.quota?.reset_at);
      renderRing("five-hour-ring", "five-hour-ring-fill", "five-hour-balance", "5 小时额度", shortQuota);
      setResetTime("five-hour-reset-time", "5 小时额度", shortQuota?.reset_at);
    } else {
      const singleData = shortVisible && !weeklyAvailable ? fiveHour : snapshot;
      const singleShort = singleData === fiveHour;
      const singleState = singleShort ? shortState : weeklyState;
      const singleLabel = singleShort ? "5 小时额度" : "周额度";
      proLeftWrap.dataset.tileWarn = String(singleState.early);
      put("weekly-label", singleLabel);
      put("pro-reset-label", singleShort ? "5 小时重置" : "周额度重置");
      renderRing("quota-ring", "weekly-ring-fill", "quota-balance", singleLabel, singleState.available ? singleData.quota : null);
      setResetTime("weekly-reset-time", singleLabel, singleData?.quota?.reset_at);
    }
  }

  function selectedTrend() {
    return chartWindow === "five-hour" && snapshot.five_hour ? snapshot.five_hour : snapshot;
  }

  function renderForecastText(statusId, deadlineId, remainderId, container, labelPrefix, windowKey, data, state) {
    const { quota, estimate } = data;
    const { available, knownEstimate, deadline, early, color } = state;
    const waiting = quota && !available ? "等待重置数据刷新" : !available ? "等待额度数据" : "暂无法估算";
    const exhausted = early && quota.remaining === 0;
    const isFiveHour = windowKey === "five-hour";
    const baseStatus = exhausted ? (isFiveHour ? "额度已耗尽" : "本周额度已耗尽")
      : early ? "预计耗尽" : knownEstimate ? "重置时约剩" : waiting;
    put(statusId, labelPrefix ? labelPrefix + " · " + baseStatus : baseStatus);
    const deadlineEl = byId(deadlineId);
    const remainderEl = byId(remainderId);
    deadlineEl.hidden = !early || exhausted;
    remainderEl.hidden = early || !knownEstimate;
    if (!deadlineEl.hidden) {
      deadlineEl.textContent = resetText(deadline);
      deadlineEl.dateTime = new Date(deadline * 1000).toISOString();
    }
    if (!remainderEl.hidden) remainderEl.textContent = pct(estimate.at_reset);
    container.dataset.forecast = color;
  }

  function renderTrend() {
    const isShort = chartWindow === "five-hour" && !!snapshot.five_hour;
    const windowKey = isShort ? "five-hour" : "weekly";
    const data = selectedTrend();
    const state = forecastState(data);
    const { quota, estimate } = data;
    const { available, knownEstimate, deadline, color } = state;
    const rateText = knownEstimate ? formatRate(estimate) : null;

    if (dualVisible) {
      tileWeekly.setAttribute("aria-pressed", String(!isShort));
      tileFive.setAttribute("aria-pressed", String(isShort));
      renderForecastText(
        "forecast-status", "forecast-deadline", "forecast-remainder",
        plusForecastCol, isShort ? "5 小时" : "周额度", windowKey, data, state,
      );
      const plusRateEl = byId("forecast-rate");
      plusRateEl.hidden = !rateText;
      if (rateText) plusRateEl.textContent = rateText;
    } else {
      renderForecastText(
        "pro-forecast-status", "pro-forecast-deadline", "pro-forecast-remainder",
        proForecastCol, "", windowKey, data, state,
      );
      const proRateEl = byId("pro-rate");
      proRateEl.hidden = !rateText;
      if (rateText) proRateEl.textContent = rateText;
    }

    trend.dataset.forecast = color;
    trend.setAttribute("aria-label", isShort ? "5 小时额度趋势" : "周额度趋势");
    const inRange = deadline != null && quota && deadline <= quota.reset_at;
    byId("chart-exhaustion").hidden = !inRange;
    trend.hidden = !available;
    renderPlot();
  }

  for (const tile of [tileWeekly, tileFive]) {
    tile.addEventListener("click", () => {
      selectWindow(tile.dataset.quotaWindow);
      renderTrend();
      resize();
    });
    tile.addEventListener("keydown", event => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      const target = tile === tileWeekly ? tileFive : tileWeekly;
      target.focus();
      selectWindow(target.dataset.quotaWindow);
      renderTrend();
      resize();
    });
  }

  fiveHourToggle.addEventListener("change", () => {
    const visible = fiveHourToggle.checked;
    snapshot.show_five_hour = visible;
    bridge?.setFiveHourVisible(visible, snapshot.account_revision);
    renderWindowOptions();
    renderTrend();
    resize();
  });

  window.hudSetData = data => {
    if (data.account_revision !== snapshot.account_revision) selectWindow("weekly");
    snapshot = data;
    put("sync-status", data.status || "自动更新");
    renderTokens(data);
    renderCompactLauncher(data);
    renderWindowOptions();
    renderTrend();
    renderCards(data.cards);
    resize();
  };

  new ResizeObserver(([entry]) => {
    if (entry.contentRect.width !== observedWidth) {
      observedWidth = entry.contentRect.width;
      renderPlot();
    }
    resize();
  }).observe(popupSurface);

  if (typeof QWebChannel !== "undefined" && window.qt) {
    new QWebChannel(window.qt.webChannelTransport, channel => {
      bridge = channel.objects.hud;
      resize();
    });
  }
})();
