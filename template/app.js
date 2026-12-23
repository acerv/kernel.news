// Everything shown comes from the JSON that build.py embeds in the page.
(() => {
  "use strict";

  const DATA = JSON.parse(document.getElementById("data").textContent);

  // story.rating, as set by build.py
  const SELECTED = 1;
  const DONT_MISS = 2;

  // ---- small helpers

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

  const settings = {
    get(name, fallback) {
      try {
        const value = localStorage.getItem("kn." + name);
        return value === null ? fallback : JSON.parse(value);
      } catch {
        return fallback;
      }
    },
    set(name, value) {
      try {
        localStorage.setItem("kn." + name, JSON.stringify(value));
      } catch {}
    },
    remove(name) {
      try {
        localStorage.removeItem("kn." + name);
      } catch {}
    },
  };

  const HTML_ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const escapeHTML = (text) =>
    String(text == null ? "" : text).replace(/[&<>"']/g, (char) => HTML_ESCAPES[char]);
  const safeURL = (url) => (/^https?:\/\//i.test(url || "") ? escapeHTML(url) : "#");
  const icon = (name) =>
    `<svg class="ic" aria-hidden="true"><use href="#i-${escapeHTML(name)}"/></svg>`;

  const indexById = (list) => Object.fromEntries(list.map((entry) => [entry.id, entry]));
  const TOPICS = indexById(DATA.topics);
  const TYPES = indexById(DATA.types);
  const SOURCES = indexById(DATA.sources);

  // ---- dates, in the reader's own time zone

  const LOCALE = "en-GB";
  const dateFormat = (options) => new Intl.DateTimeFormat(LOCALE, options);
  const shortDate = dateFormat({ day: "numeric", month: "short" });
  const longDate = dateFormat({ weekday: "long", day: "numeric", month: "long" });
  const fullDate = dateFormat({ weekday: "long", day: "numeric", month: "long", year: "numeric" });
  const tickDate = dateFormat({ weekday: "short", day: "numeric", month: "short" });
  const stampDate = dateFormat({
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  const formatNumber = (number) => number.toLocaleString(LOCALE);
  const thisYear = new Date().getFullYear();
  const MS_PER_DAY = 864e5;

  // A calendar day as "2026-12-17", and back.
  const twoDigits = (number) => String(number).padStart(2, "0");
  const dayKey = (date) =>
    `${date.getFullYear()}-${twoDigits(date.getMonth() + 1)}-${twoDigits(date.getDate())}`;
  const parseDay = (key) => {
    const [year, month, day] = key.split("-").map(Number);
    return new Date(year, month - 1, day);
  };
  const dayLabel = (key) => {
    const date = parseDay(key);
    return (date.getFullYear() === thisYear ? longDate : fullDate).format(date);
  };

  // ---- what this browser remembers

  let openInNewTab = settings.get("newtab", true);
  let rememberFilters = settings.get("remember", true);

  const currentIds = new Set(DATA.stories.map((story) => story.id));

  // Favourites, by story id. Each one is a copy of the story, so it can still
  // be shown after the story has left the site's data. One that cannot be
  // shown either way is forgotten.
  function loadFavourites() {
    const canBeShown = ([id, saved]) =>
      currentIds.has(id) || (saved && saved.id === id && saved.title);
    return Object.fromEntries(Object.entries(settings.get("fav", {}) || {}).filter(canBeShown));
  }
  let favourites = loadFavourites();

  const SAVED_FIELDS = [
    "id",
    "title",
    "url",
    "published",
    "added",
    "summary",
    "source",
    "type",
    "topics",
    "rating",
    "refs",
    "paywalled",
  ];
  const copyForFavourites = (story) =>
    Object.fromEntries(SAVED_FIELDS.map((field) => [field, story[field]]));

  // ---- the stories

  const departedFavourites = Object.entries(favourites)
    .filter(([id]) => !currentIds.has(id))
    .map(([, saved]) => ({ ...saved, gone: true }));

  const STORIES = DATA.stories.concat(departedFavourites);
  STORIES.sort((a, b) => b.published - a.published);
  for (const story of STORIES) {
    story.day = dayKey(new Date(story.published * 1000));
    story.refs = Array.isArray(story.refs) ? story.refs : [];
    story.topics = Array.isArray(story.topics) ? story.topics : [];
    story.searchText = [
      story.title,
      story.summary,
      (SOURCES[story.source] || {}).label,
      ...story.topics.map((id) => (TOPICS[id] || {}).label),
      (TYPES[story.type] || {}).label,
      ...story.refs.map((ref) => ref[0]),
    ]
      .join(" ")
      .toLowerCase();
  }
  const storyById = new Map(STORIES.map((story) => [story.id, story]));

  // "New since your last visit" is measured against the newest story of the
  // previous session. The mark is kept for the whole session, so a reload
  // does not make the new stories look old.
  const newestAdded = DATA.stories.reduce((latest, story) => Math.max(latest, story.added), 0);
  let seenUntil = null;
  function setSeenUntil(time) {
    seenUntil = +time || 0;
    try {
      sessionStorage.setItem("kn.base", seenUntil);
    } catch {}
  }
  try {
    seenUntil = sessionStorage.getItem("kn.base");
  } catch {}
  setSeenUntil(seenUntil === null ? settings.get("seen", newestAdded) : seenUntil);
  settings.set("seen", newestAdded);
  const isNew = (story) => story.added > seenUntil && !story.gone;

  // ---- filters

  const storiesPerSource = {};
  for (const story of DATA.stories) {
    storiesPerSource[story.source] = (storiesPerSource[story.source] || 0) + 1;
  }
  const sourcesByVolume = DATA.sources
    .slice()
    .sort((a, b) => (storiesPerSource[b.id] || 0) - (storiesPerSource[a.id] || 0));

  // The three groups of checkboxes. `field` names the filter and the URL
  // parameter, `idsOf` gives the options a story belongs to.
  const FACETS = [
    {
      field: "type",
      idsOf: (story) => [story.type],
      title: "Type",
      options: DATA.types,
      tip:
        "Who is speaking: a release announcement, the press, a kernel developer, " +
        "a project or a company, a mailing list, the community.",
    },
    {
      field: "topic",
      idsOf: (story) => story.topics,
      title: "Topic",
      options: DATA.topics,
      tip:
        "What the story is about, often more than one thing. Assigned by keyword rules, " +
        "so now and then it is wrong.",
    },
    {
      field: "source",
      idsOf: (story) => [story.source],
      title: "Source",
      options: sourcesByVolume,
      tip: "Where the story was collected from.",
    },
  ];

  const TOPIC_FACET = FACETS.find((facet) => facet.field === "topic");

  // Ready-made filter sets, written the way they appear in the URL.
  const PRESETS = [
    { id: "sel", label: "The selection", query: "" },
    { id: "hot", label: "Don't miss only", query: "show=hot" },
    { id: "core", label: "Core kernel", query: "topic=sched,mm,fs,net,bpf,virt,rust,core" },
    { id: "hw", label: "Hardware & drivers", query: "topic=gpu,drivers,arch,power" },
    { id: "sec", label: "Security, CVEs included", query: "topic=security&show=all" },
    { id: "rel", label: "Releases", query: "topic=releases" },
    { id: "all", label: "Everything", query: "show=all" },
  ];

  // The filters in force. `show` is "selected", "hot" (don't miss only) or
  // "all" (filtered stories too). A facet is null when it lets everything
  // through, otherwise the Set of ticked ids. `hiding` has the fields of the facets
  // that are about what is not ticked: "hide these" was used on them.
  const noFilters = () => ({
    search: "",
    show: "selected",
    favouritesOnly: false,
    type: null,
    topic: null,
    source: null,
    hiding: new Set(),
  });
  let filters = noFilters();

  // The filters a shared link came with, as a query string. They are not the reader's
  // own, so they are not remembered unless the reader changes them.
  let filtersFromLink = null;

  // The value of a facet: ticking nothing and ticking everything both mean "no filter".
  const facetValue = (facet, ids) =>
    ids.length === 0 || ids.length === facet.options.length ? null : new Set(ids);

  function setFacet(facet, ids) {
    filters[facet.field] = facetValue(facet, ids);
    if (!filters[facet.field]) filters.hiding.delete(facet.field);
  }

  // One ticked topic is enough to show a story, one hidden topic is enough to hide it.
  function passesFacet(story, facet, given) {
    const ticked = given[facet.field];
    if (!ticked) return true;
    const isTicked = (id) => ticked.has(id);
    const ids = facet.idsOf(story);
    return given.hiding.has(facet.field) ? ids.every(isTicked) : ids.some(isTicked);
  }

  // A set of filters as a URL query string. With `withoutSearch` the search words and
  // the favourites view are left out: that is the form presets and "my
  // filters" are stored in.
  function toQuery(given, withoutSearch) {
    const params = new URLSearchParams();
    if (!withoutSearch && given.search) params.set("q", given.search);
    if (!withoutSearch && given.favouritesOnly) params.set("fav", "1");
    if (given.show !== "selected") params.set("show", given.show);
    for (const facet of FACETS) {
      const ticked = given[facet.field];
      if (!ticked) continue;
      const ids = facet.options.map((option) => option.id);
      // "bpf,mm" shows these two, "-bpf,-mm" hides them.
      const names = given.hiding.has(facet.field)
        ? ids.filter((id) => !ticked.has(id)).map((id) => "-" + id)
        : ids.filter((id) => ticked.has(id));
      params.set(facet.field, names.join(","));
    }
    return params.toString().replace(/%2C/g, ",");
  }

  function fromQuery(query) {
    const params = new URLSearchParams(query);
    const result = noFilters();
    result.search = (params.get("q") || "").slice(0, 200);
    result.favouritesOnly = params.get("fav") === "1";
    if (params.get("show") === "all" || params.get("show") === "hot") {
      result.show = params.get("show");
    }
    for (const facet of FACETS) {
      const value = params.get(facet.field);
      if (value === null) continue;
      const ids = facet.options.map((option) => option.id);
      const names = value.split(",").filter(Boolean);
      const hiding = names.every((name) => name[0] === "-");
      const ticked = hiding
        ? ids.filter((id) => !names.includes("-" + id))
        : ids.filter((id) => names.includes(id));
      result[facet.field] = facetValue(facet, ticked);
      if (hiding && result[facet.field]) result.hiding.add(facet.field);
    }
    return result;
  }

  // Two query strings that mean the same filters compare equal after this.
  const canonical = (query) => toQuery(fromQuery(query), true);

  // "My filters": one saved filter set, null until the reader saves one.
  const myFilters = () => settings.get("mine", null);
  const usingMyFilters = () =>
    myFilters() !== null &&
    !filters.favouritesOnly &&
    toQuery(filters, true) === canonical(myFilters());

  const searchWords = (given) => given.search.toLowerCase().split(/\s+/).filter(Boolean);

  // Does the story pass the filters? `exceptField` leaves one facet out, to
  // count what ticking a box of that facet would show.
  function matches(story, given, exceptField) {
    if (given.favouritesOnly) {
      if (!favourites[story.id]) return false;
    } else {
      if (story.gone) return false;
      if (given.show === "hot" && story.rating < DONT_MISS) return false;
      if (given.show === "selected" && story.rating < SELECTED) return false;
    }
    for (const facet of FACETS) {
      if (facet.field !== exceptField && !passesFacet(story, facet, given)) return false;
    }
    for (const word of given.words) {
      if (!story.searchText.includes(word)) return false;
    }
    return true;
  }

  // ---- the list

  const listEl = $("#list");
  const moreEl = $("#more");
  const BATCH = 60; // stories rendered at a time
  let visible = []; // the stories that pass the filters
  let rendered = 0; // how many of them are in the page
  let lastDayRendered = "";

  const linkAttributes = () =>
    openInNewTab ? ' target="_blank" rel="noopener"' : ' rel="noopener"';

  function storyHTML(story) {
    // Of its topics, show the one the reader asked for, or else the main one.
    const topicId = story.topics.find((id) => filters.topic?.has(id)) || story.topics[0];
    const topic = TOPICS[topicId] || { label: "Other", icon: "hash" };
    const type = TYPES[story.type] || { label: "", icon: "paper" };
    const source = SOURCES[story.source] || { label: (story.refs[0] || [""])[0] };
    const published = new Date(story.published * 1000);
    const isFavourite = !!favourites[story.id];
    const attributes = linkAttributes();

    let classes = "it";
    if (story.rating === DONT_MISS) classes += " k-hot";
    else if (story.rating < SELECTED) classes += " k-low";
    if (isFavourite) classes += " is-fav";
    if (isNew(story)) classes += " new";

    const refs = story.refs
      .map((ref) => `<a href="${safeURL(ref[1])}"${attributes}>${escapeHTML(ref[0])}</a>`)
      .join(" · ");
    const paywall = story.paywalled
      ? `<span class="pay" data-tip="Subscribers only for the first week">${icon("lock")}</span>`
      : "";
    const summary = story.summary ? `<p>${escapeHTML(story.summary)}</p>` : "";

    return (
      `<article class="${classes}" id="n-${escapeHTML(story.id)}" data-i="${escapeHTML(story.id)}">` +
      `<div class="when">` +
      `<time datetime="${story.day}" title="${escapeHTML(fullDate.format(published))}">` +
      escapeHTML(shortDate.format(published)) +
      `</time>` +
      `<button type="button" class="fav" aria-pressed="${isFavourite}"` +
      ` aria-label="${favouriteLabel(isFavourite)}">${icon("heart")}</button>` +
      `</div>` +
      `<div class="body">` +
      `<h3><a href="${safeURL(story.url)}"${attributes}>` +
      `<span class="src" data-tip="${escapeHTML(type.label + " · " + source.label)}">${icon(type.icon)}</span>` +
      escapeHTML(story.title) +
      paywall +
      `</a></h3>` +
      `<span class="cat">${icon(topic.icon)}${escapeHTML(topic.label)}</span>` +
      summary +
      `<div class="refs">${refs}</div>` +
      `</div></article>`
    );
  }
  const favouriteLabel = (isFavourite) =>
    isFavourite ? "Remove from favourites" : "Add to favourites";

  function renderMore(count) {
    const end = Math.min(visible.length, rendered + count);
    let html = "";
    for (; rendered < end; rendered++) {
      const story = visible[rendered];
      if (story.day !== lastDayRendered) {
        lastDayRendered = story.day;
        html +=
          `<div class="day" id="d-${story.day}" data-d="${story.day}">` +
          `<span>${escapeHTML(dayLabel(story.day))}</span></div>`;
      }
      html += storyHTML(story);
    }
    listEl.insertAdjacentHTML("beforeend", html);
    moreEl.hidden = rendered >= visible.length;
  }

  function fillViewport() {
    while (rendered < visible.length && moreEl.getBoundingClientRect().top < innerHeight + 800) {
      renderMore(BATCH);
    }
  }

  function renderUpTo(index) {
    while (rendered <= index && rendered < visible.length) renderMore(BATCH);
  }

  function applyFilters(keepScroll) {
    filters.words = searchWords(filters);
    visible = STORIES.filter((story) => matches(story, filters));
    listEl.textContent = "";
    rendered = 0;
    lastDayRendered = "";
    renderMore(BATCH);
    $("#none").hidden = visible.length > 0;
    updateCounts();
    syncForm();
    syncURL(keepScroll);
    drawTimeline();
    if (!keepScroll) scrollTo(0, 0);
    fillViewport();
    markCurrentDay();
  }

  function updateCounts() {
    for (const facet of FACETS) {
      const countByOption = {};
      for (const story of STORIES) {
        if (!matches(story, filters, facet.field)) continue;
        for (const id of facet.idsOf(story)) countByOption[id] = (countByOption[id] || 0) + 1;
      }
      for (const label of $$(`fieldset[data-key="${facet.field}"] label`)) {
        const count = countByOption[$("input", label).value] || 0;
        $(".n", label).textContent = formatNumber(count);
        label.classList.toggle("zero", !count);
      }
    }
    const newCount = visible.filter(isNew).length;
    $("#newc").innerHTML = newCount
      ? `<b>${formatNumber(newCount)} new</b> since your last visit · ` +
        `<button type="button" class="linkbtn" id="seen">mark as seen</button> · `
      : "";
    $("#count").textContent =
      visible.length === 1 ? "1 story" : formatNumber(visible.length) + " stories";
  }

  // ---- keeping the controls, the URL and the filters in step

  // The topic filter the bar was last opened for: the bar opens for a ticked topic on
  // a wrapped row, but a filter change elsewhere must not undo "Less".
  let shownTopics = null;

  function syncBar() {
    const saved = myFilters();
    $("#favn").textContent = Object.keys(favourites).length || "";
    setPressed($("#b-fav"), filters.favouritesOnly);
    $("#b-mine").hidden = saved === null;
    setPressed($("#b-mine"), usingMyFilters());
    $("#delmine").hidden = saved === null;

    const topicFilter = filters.topic ? [...filters.topic].sort().join() : "";
    const topicsChanged = topicFilter !== shownTopics;
    shownTopics = topicFilter;
    for (const button of topicButtons) {
      const id = button.dataset.topic;
      const pressed = id ? Boolean(filters.topic?.has(id)) : !filters.topic;
      setPressed(button, pressed);
      if (topicsChanged && pressed && button.offsetTop > 0) showAllTopics(true);
    }

    const facetsInUse = FACETS.filter((facet) => filters[facet.field]).length;
    $("#filtn").textContent = facetsInUse + (filters.show === "selected" ? 0 : 1) || "";
  }

  function syncForm() {
    for (const facet of FACETS) {
      const ticked = filters[facet.field];
      for (const box of $$(`fieldset[data-key="${facet.field}"] input`)) {
        box.checked = Boolean(ticked?.has(box.value));
      }
    }
    $("#low").checked = filters.show === "all";
    $(".onlyhot").classList.toggle("on", filters.show === "hot");

    const searchBox = $("#q");
    if (searchBox.value !== filters.search && document.activeElement !== searchBox) {
      searchBox.value = filters.search;
    }

    const current = toQuery(filters, true);
    const preset = PRESETS.find((candidate) => canonical(candidate.query) === current);
    $("#preset").value = preset ? preset.id : "custom";
    syncBar();
  }

  // A link to a story has done its job once the reader changes the filters.
  function syncURL(keepHash) {
    const query = toQuery(filters);
    try {
      history.replaceState(
        null,
        "",
        location.pathname + (query ? "?" + query : "") + (keepHash ? location.hash : ""),
      );
    } catch {}
    saveFilters();
  }

  function saveFilters() {
    const query = toQuery(filters, true);
    if (!rememberFilters || query === filtersFromLink) return;
    filtersFromLink = null;
    settings.set("filters", query);
  }

  function readForm() {
    for (const facet of FACETS) {
      const ticked = $$(`fieldset[data-key="${facet.field}"] input:checked`);
      setFacet(
        facet,
        ticked.map((box) => box.value),
      );
    }
  }

  // Replace the filters but keep what is typed in the search box.
  function setFilters(newFilters) {
    newFilters.search = filters.search;
    filters = newFilters;
  }

  // ---- the buttons under and next to the search box

  const setPressed = (button, pressed) => button.setAttribute("aria-pressed", pressed);

  const selectedPerTopic = {};
  for (const story of DATA.stories) {
    if (story.rating < SELECTED) continue;
    for (const id of story.topics) selectedPerTopic[id] = (selectedPerTopic[id] || 0) + 1;
  }
  const topicsByVolume = DATA.topics
    .slice()
    .sort((a, b) => (selectedPerTopic[b.id] || 0) - (selectedPerTopic[a.id] || 0));
  const topicsEl = $("#topics");
  topicsEl.innerHTML = [{ id: "", label: "All" }, ...topicsByVolume]
    .map(
      (topic) =>
        `<button type="button" data-topic="${escapeHTML(topic.id)}">${escapeHTML(topic.label)}</button>`,
    )
    .join("");
  const topicButtons = $$("button", topicsEl);

  function showAllTopics(all) {
    topicsEl.classList.toggle("open", all);
    $("#moretopics").textContent = all ? "Less" : "More";
    $("#moretopics").setAttribute("aria-expanded", all);
  }
  showAllTopics(false);
  $("#moretopics").addEventListener("click", () => {
    showAllTopics(!topicsEl.classList.contains("open"));
  });

  topicsEl.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    const id = button.dataset.topic;
    const ticked = new Set(id ? filters.topic : []);
    if (id && !ticked.delete(id)) ticked.add(id);
    setFacet(TOPIC_FACET, [...ticked]);
    applyFilters();
  });

  $("#b-fav").addEventListener("click", () => {
    filters.favouritesOnly = !filters.favouritesOnly;
    applyFilters();
  });
  $("#b-mine").addEventListener("click", () => {
    setFilters(usingMyFilters() ? noFilters() : fromQuery(myFilters()));
    applyFilters();
  });
  $("#b-filters").addEventListener("click", () => $("#filters").showModal());

  // ---- the Filters panel

  const facetHTML = (facet) =>
    `<fieldset data-key="${facet.field}">` +
    `<legend>${escapeHTML(facet.title)} ` +
    `<button type="button" class="q" data-tip="${escapeHTML(facet.tip)}"` +
    ` aria-label="${escapeHTML(facet.tip)}">${icon("help")}</button>` +
    `<button type="button" class="bulk" data-bulk="invert"` +
    ` data-tip="Show everything except what is ticked">hide these</button>` +
    `<button type="button" class="bulk" data-bulk="clear">clear</button>` +
    `</legend><div>` +
    facet.options.map(optionHTML).join("") +
    `</div></fieldset>`;
  const optionHTML = (option) =>
    `<label><input type="checkbox" value="${escapeHTML(option.id)}"> ` +
    `<span class="cat">${option.icon ? icon(option.icon) : ""}` +
    `<span class="tx">${escapeHTML(option.label)}</span></span> ` +
    `<span class="n"></span></label>`;

  $("#facets").innerHTML = FACETS.map(facetHTML).join("");
  $("#preset").innerHTML =
    PRESETS.map(
      (preset) => `<option value="${preset.id}">${escapeHTML(preset.label)}</option>`,
    ).join("") + `<option value="custom" disabled>Custom</option>`;

  const countRated = (test) => formatNumber(DATA.stories.filter(test).length);
  $("#l-all").textContent = formatNumber(DATA.stories.length);
  $("#l-sel").textContent = countRated((story) => story.rating >= SELECTED);
  $("#l-hot").textContent = countRated((story) => story.rating === DONT_MISS);
  $("#l-low").textContent = countRated((story) => story.rating < SELECTED);
  $("#upd").textContent = stampDate.format(new Date(DATA.updated * 1000));

  $("#form").addEventListener("change", (event) => {
    const control = event.target;
    if (control.id === "preset") {
      const preset = PRESETS.find((candidate) => candidate.id === control.value);
      if (preset) setFilters(fromQuery(preset.query));
    } else if (control.id === "low") {
      filters.show = control.checked ? "all" : "selected";
    } else {
      readForm();
    }
    applyFilters();
  });

  $("#form").addEventListener("click", (event) => {
    const bulkButton = event.target.closest(".bulk");
    if (bulkButton) {
      const fieldset = bulkButton.closest("fieldset");
      const invert = bulkButton.dataset.bulk === "invert";
      for (const box of $$("input", fieldset)) box.checked = invert && !box.checked;
      const field = fieldset.dataset.key;
      if (invert && !filters.hiding.delete(field)) filters.hiding.add(field);
      readForm();
      applyFilters();
    } else if (event.target.closest(".onlyhot")) {
      filters.show = filters.show === "hot" ? "selected" : "hot";
      applyFilters();
    }
  });

  $("#reset").addEventListener("click", () => {
    filters = noFilters();
    $("#q").value = "";
    applyFilters();
  });

  // ---- search

  let searchTimer = 0;
  $("#q").addEventListener("input", (event) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      filters.search = event.target.value.trim();
      applyFilters();
    }, 90);
  });

  // "/" jumps to the search box; Escape clears it, then leaves it.
  document.addEventListener("keydown", (event) => {
    const searchBox = $("#q");
    const typingElsewhere = $("input:not([type=checkbox]):focus, select:focus");
    const plainSlash = event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey;
    if (plainSlash && !typingElsewhere && !$("dialog[open]")) {
      event.preventDefault();
      searchBox.focus();
      searchBox.select();
    } else if (event.key === "Escape" && document.activeElement === searchBox) {
      if (searchBox.value) {
        searchBox.value = "";
        filters.search = "";
        applyFilters();
      } else {
        searchBox.blur();
      }
    }
  });

  // ---- favourites

  listEl.addEventListener("click", (event) => {
    const heart = event.target.closest(".fav");
    if (!heart) return;
    const article = heart.closest(".it");
    const id = article.dataset.i;
    const isFavourite = !favourites[id];

    favourites = loadFavourites(); // another tab may have changed them
    if (isFavourite) favourites[id] = copyForFavourites(storyById.get(id));
    else delete favourites[id];
    settings.set("fav", favourites);

    if (filters.favouritesOnly && !isFavourite) {
      removeFromList(article, id);
    } else {
      article.classList.toggle("is-fav", isFavourite);
      heart.setAttribute("aria-pressed", isFavourite);
      heart.setAttribute("aria-label", favouriteLabel(isFavourite));
    }
    syncBar();
  });

  // A story un-favourited in the favourites view leaves the list at once,
  // and takes its day heading along when it was the day's only story.
  function removeFromList(article, id) {
    const previous = article.previousElementSibling;
    const next = article.nextElementSibling;
    article.remove();
    const dayIsEmpty =
      previous && previous.classList.contains("day") && (!next || next.classList.contains("day"));
    if (dayIsEmpty) previous.remove();

    visible = visible.filter((story) => story.id !== id);
    rendered = Math.max(0, rendered - 1);
    lastDayRendered = rendered ? visible[rendered - 1].day : "";
    $("#none").hidden = visible.length > 0;
    updateCounts();
    drawTimeline();
    fillViewport();
    markCurrentDay();
  }

  // "mark as seen": nothing counts as new any more.
  $(".count").addEventListener("click", (event) => {
    if (event.target.id !== "seen") return;
    setSeenUntil(newestAdded);
    for (const article of $$(".it.new", listEl)) article.classList.remove("new");
    updateCounts();
  });

  // ---- kernel.org status box

  function renderStatus() {
    const status = DATA.status || {};
    const box = $("#now");
    if (!status.mainline) {
      box.hidden = true;
      return;
    }
    const attributes = linkAttributes();
    // The CVEs fixed in the current mainline cycle, then in the previous one.
    const cvesHTML = (cves) =>
      cves
        .map(
          (cve, index) =>
            `<a class="rel cves" href="${safeURL(cve.url)}"${attributes}` +
            ` data-tip="CVEs announced so far with a fix in the ${escapeHTML(cve.cycle)} cycle">` +
            `<b>${Number(cve.count)}</b>` +
            `<small>${index ? `in ${escapeHTML(cve.cycle)}` : "CVEs fixed"}</small></a>`,
        )
        .join("");
    const releaseHTML = (release, note = "") =>
      `<a class="rel${release.eol ? " eol" : ""}" href="${safeURL(release.url)}"${attributes}` +
      `${release.eol ? ' data-tip="End of life"' : ""}>` +
      `<b>${escapeHTML(release.version)}</b>` +
      `<small>${escapeHTML(shortDate.format(new Date(release.released * 1000)))}` +
      `${note ? ` · ${escapeHTML(note)}` : ""}</small></a>` +
      (release.cves ? cvesHTML(release.cves) : "");
    const releasesHTML = (releases) => releases.map((release) => releaseHTML(release)).join("");

    // A final release stays the mainline version until the next rc1 is tagged.
    const mergeWindow = /^\d+\.\d+$/.test(status.mainline.version);
    const mainlineHTML = releaseHTML(status.mainline, mergeWindow ? "merge window open" : "");
    let rows = `<dt>mainline</dt><dd class="lead">${mainlineHTML}</dd>`;
    if ((status.stable || []).length)
      rows += `<dt>stable</dt><dd>${releasesHTML(status.stable)}</dd>`;
    if ((status.longterm || []).length)
      rows += `<dt>longterm</dt><dd>${releasesHTML(status.longterm)}</dd>`;
    if (status.next) rows += `<dt>linux-next</dt><dd>${releaseHTML(status.next)}</dd>`;

    box.innerHTML =
      `<div class="now-head"><i></i>kernel.org</div>` +
      `<dl class="rels">${rows}</dl>` +
      (status.cycle ? cycleHTML(status.cycle) : "");
    box.hidden = false;
  }

  function cycleHTML(cycle) {
    const steps = cycle.steps.map((step, index) => {
      let classes = "";
      if (index < cycle.current) classes = "done";
      else if (index === cycle.current) classes = "cur";
      if (index === 0) classes += " mw";
      return `<i class="${classes}" data-tip="${escapeHTML(step)}"></i>`;
    });
    return (
      `<div class="cycle" role="img" aria-label="${escapeHTML(cycle.note)}">${steps.join("")}</div>` +
      `<p class="now-note">${escapeHTML(cycle.note)}</p>`
    );
  }

  // The bar over the list grows when all the topics are shown: whatever is scrolled to
  // must stop below it.
  const topEl = $(".top");
  new ResizeObserver(() => {
    document.documentElement.style.scrollPaddingTop = topEl.offsetHeight + "px";
  }).observe(topEl);

  // ---- timeline: one tick per calendar day, from the newest story shown
  // down to the oldest. Hover to see a day, click to go there.

  const timelineEl = $("#tl");
  const ticksEl = $(".tk", timelineEl);
  const timelineTipEl = $(".tt", timelineEl);
  let timelineDays = []; // Date objects, newest first
  let storiesPerDay = new Map(); // day key -> number of visible stories
  let lastJump = {}; // the day last jumped to, and where the page was scrolled to for it

  function drawTimeline() {
    lastJump = {};
    storiesPerDay = new Map();
    for (const story of visible) {
      storiesPerDay.set(story.day, (storiesPerDay.get(story.day) || 0) + 1);
    }
    const newest = visible.length ? parseDay(visible[0].day) : null;
    const oldest = visible.length ? parseDay(visible[visible.length - 1].day) : null;
    const days = newest ? Math.round((newest - oldest) / MS_PER_DAY) + 1 : 0;
    if (days < 4 || days > 800) {
      timelineEl.hidden = true;
      timelineDays = [];
      return;
    }
    timelineDays = Array.from(
      { length: days },
      (_, index) => new Date(newest.getFullYear(), newest.getMonth(), newest.getDate() - index),
    );
    timelineEl.style.height = Math.min(days * 5, Math.max(120, innerHeight - 200)) + "px";
    ticksEl.innerHTML = timelineDays
      .map((date, index) => {
        const count = storiesPerDay.get(dayKey(date)) || 0;
        const top = ((index / (days - 1)) * 100).toFixed(2);
        return `<i class="${count ? "on" : ""}" style="top:${top}%; --stories:${count}"></i>`;
      })
      .join("");
    timelineEl.hidden = false;
  }

  // The day with stories closest to the mouse.
  function timelineIndexAt(event) {
    const box = ticksEl.getBoundingClientRect();
    const fraction = Math.min(1, Math.max(0, (event.clientY - box.top) / box.height));
    const distance = (index) => Math.abs(index - fraction * (timelineDays.length - 1));
    return [...timelineDays.keys()]
      .filter((index) => storiesPerDay.has(dayKey(timelineDays[index])))
      .reduce((closest, index) => (distance(index) < distance(closest) ? index : closest));
  }

  timelineEl.addEventListener("mousemove", (event) => {
    if (!timelineDays.length) return;
    const index = timelineIndexAt(event);
    const date = timelineDays[index];
    const count = storiesPerDay.get(dayKey(date));
    timelineTipEl.innerHTML =
      escapeHTML(tickDate.format(date)) + `<small>${formatNumber(count)}</small>`;
    timelineTipEl.style.top = (index / (timelineDays.length - 1)) * 100 + "%";
    timelineTipEl.hidden = false;
  });
  timelineEl.addEventListener("mouseleave", () => {
    timelineTipEl.hidden = true;
  });
  timelineEl.addEventListener("click", (event) => {
    if (timelineDays.length) jumpToDay(dayKey(timelineDays[timelineIndexAt(event)]));
  });

  function jumpToDay(day) {
    renderUpTo(visible.findIndex((story) => story.day === day));
    document.getElementById("d-" + day).scrollIntoView({ block: "start" });
    lastJump = { day, scrollY };
    markCurrentDay();
  }

  // The story being read is the first one with its title below this height: the bottom
  // edge of the bar on top. The last stories never get up there, so over the last
  // screen of the page the line moves down to them.
  function readingLine() {
    const barHeight = topEl.offsetHeight;
    const scrollable = document.documentElement.scrollHeight - innerHeight;
    if (!moreEl.hidden || scrollable <= 0) return barHeight;
    const lastScreen = Math.min(innerHeight, scrollable);
    const progress = Math.max(0, 1 - (scrollable - scrollY) / lastScreen);
    return barHeight + progress * (innerHeight - barHeight);
  }

  function dayBeingRead() {
    if (scrollY === lastJump.scrollY) return lastJump.day;
    const line = readingLine();
    const topOf = (title) => title.getBoundingClientRect().top;
    const titles = $$("h3", listEl).filter((title) => topOf(title) < innerHeight);
    const title = titles.find((title) => topOf(title) >= line) || titles.at(-1) || $("h3", listEl);
    return storyById.get(title.closest(".it").dataset.i).day;
  }

  function markCurrentDay() {
    if (timelineEl.hidden || !timelineDays.length) return;
    const previousTick = $(".cur", ticksEl);
    if (previousTick) previousTick.classList.remove("cur");
    const day = dayBeingRead();
    const index = timelineDays.findIndex((date) => dayKey(date) === day);
    if (index >= 0) ticksEl.children[index].classList.add("cur");
  }

  // Scrolling renders more stories and moves the highlight, once per frame.
  let scrollHandled = true;
  addEventListener(
    "scroll",
    () => {
      $("#tip").hidden = true;
      if (!scrollHandled) return;
      scrollHandled = false;
      requestAnimationFrame(() => {
        scrollHandled = true;
        fillViewport();
        markCurrentDay();
      });
    },
    { passive: true },
  );
  addEventListener("resize", () => {
    drawTimeline();
    markCurrentDay();
  });

  // ---- tooltips, for anything with a data-tip attribute

  const tooltipEl = $("#tip");
  function showTooltip(target) {
    tooltipEl.textContent = target.dataset.tip;
    // An open dialog covers the rest of the page, so the tooltip moves into it.
    (target.closest("dialog") || document.body).append(tooltipEl);
    tooltipEl.hidden = false;
    const box = target.getBoundingClientRect();
    const width = tooltipEl.offsetWidth;
    const height = tooltipEl.offsetHeight;
    // Below the element, or above it when there is no room below.
    let top = box.bottom + 7;
    if (top + height > innerHeight - 8) top = box.top - height - 7;
    const left = box.left + box.width / 2 - width / 2;
    tooltipEl.style.left = Math.min(innerWidth - width - 8, Math.max(8, left)) + "px";
    tooltipEl.style.top = top + "px";
  }
  function tooltipFor(event) {
    const target = event.target.closest && event.target.closest("[data-tip]");
    if (target) showTooltip(target);
    else tooltipEl.hidden = true;
  }
  document.addEventListener("mouseover", tooltipFor);
  document.addEventListener("focusin", tooltipFor);
  document.addEventListener("focusout", () => {
    tooltipEl.hidden = true;
  });

  // ---- the About dialog

  for (const dialog of $$("dialog")) {
    // A click on the backdrop closes the dialog.
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
  }
  $("#b-about").addEventListener("click", () => $("#about").showModal());
  for (const tab of $$("#about [role=tab]")) {
    tab.addEventListener("click", () => {
      for (const other of $$("#about [role=tab]"))
        other.setAttribute("aria-selected", other === tab);
      for (const pane of $$("#about .pane"))
        pane.hidden = pane.id !== tab.getAttribute("aria-controls");
      $("#ptitle").textContent = tab.textContent;
      $("#about .panes").scrollTop = 0;
    });
  }
  $("#srcs").innerHTML = sourcesByVolume
    .map(
      (source) =>
        `<li><a href="${safeURL(source.home)}" target="_blank" rel="noopener">${escapeHTML(source.label)}</a>` +
        `<span class="n">${formatNumber(storiesPerSource[source.id] || 0)}</span></li>`,
    )
    .join("");
  $("#stamp").innerHTML =
    `${formatNumber(DATA.stories.length)} stories from ${DATA.sources.length} sources<br>` +
    `updated ${escapeHTML(stampDate.format(new Date(DATA.updated * 1000)))}`;

  // ---- the Settings dialog

  function syncSettings() {
    const light = document.documentElement.dataset.theme === "light";
    for (const button of $$("#theme button")) {
      button.classList.toggle("on", (button.dataset.v === "light") === light);
    }
    $("#o-newtab").checked = openInNewTab;
    $("#o-remember").checked = rememberFilters;
  }

  $("#b-prefs").addEventListener("click", () => {
    syncSettings();
    $("#minemsg").textContent = "";
    $("#prefs").showModal();
  });

  // The browser's own bars take the colour of the page.
  function syncThemeColor() {
    const background = getComputedStyle(document.documentElement).getPropertyValue("--bg");
    $('meta[name="theme-color"]').content = background.trim();
  }

  function setTheme(theme) {
    if (theme === "light") document.documentElement.dataset.theme = "light";
    else delete document.documentElement.dataset.theme;
    settings.set("theme", theme);
    syncThemeColor();
    syncSettings();
  }
  $("#theme").addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (button) setTheme(button.dataset.v);
  });

  $("#o-newtab").addEventListener("change", (event) => {
    openInNewTab = event.target.checked;
    settings.set("newtab", openInNewTab);
    renderStatus();
    applyFilters(true);
  });
  $("#o-remember").addEventListener("change", (event) => {
    rememberFilters = event.target.checked;
    settings.set("remember", rememberFilters);
    if (rememberFilters) settings.set("filters", toQuery(filters, true));
    else settings.remove("filters");
  });

  $("#savemine").addEventListener("click", () => {
    const query = toQuery(filters, true);
    if (!query) {
      $("#minemsg").textContent = "these are the default filters: change them first";
      return;
    }
    settings.set("mine", query);
    $("#minemsg").textContent = "saved";
    syncBar();
  });
  $("#delmine").addEventListener("click", () => {
    settings.remove("mine");
    $("#minemsg").textContent = "";
    syncBar();
  });

  // "Forget everything": remove all this site keeps in the browser.
  $("#wipe").addEventListener("click", () => {
    try {
      for (const key of Object.keys(localStorage)) {
        if (key.startsWith("kn.")) localStorage.removeItem(key);
      }
      sessionStorage.removeItem("kn.base");
    } catch {}
    location.href = location.pathname;
  });

  // ---- newer stories on the server: offer to reload

  const servedOverHTTP = /^https?:$/.test(location.protocol);
  if (servedOverHTTP) {
    setInterval(
      async () => {
        try {
          const response = await fetch("build.json?" + Date.now(), { cache: "no-store" });
          if (!response.ok) return;
          const { updated } = await response.json();
          if (updated > DATA.updated) $("#toast").hidden = false;
        } catch {}
      },
      10 * 60 * 1000,
    );
  }
  $("#toast").addEventListener("click", () => location.reload());

  // ---- start: filters from the address, else the remembered ones

  if (location.search.length > 1) {
    filters = fromQuery(location.search);
    filtersFromLink = toQuery(filters, true);
  } else if (rememberFilters) {
    const remembered = settings.get("filters", "");
    if (typeof remembered === "string" && remembered) filters = fromQuery(remembered);
  }

  // A link to one story (#n-<id>) shows everything when the filters hide that story.
  const linkedStory = DATA.stories.find((story) => "#n-" + story.id === location.hash);
  filters.words = searchWords(filters);
  if (linkedStory && !matches(linkedStory, filters)) {
    filters = fromQuery("show=all");
    filtersFromLink = toQuery(filters, true);
  }

  $("#q").value = filters.search;
  syncThemeColor();
  renderStatus();
  applyFilters(true);

  if (linkedStory) {
    renderUpTo(visible.indexOf(linkedStory));
    const article = document.getElementById("n-" + linkedStory.id);
    article.scrollIntoView({ block: "center" });
    article.classList.add("flash");
  }
})();
