(function () {
  var root = document.querySelector("[data-product-paths]");
  if (!root) return;

  var status = document.getElementById("paths-selection");
  var rows = [].slice.call(root.querySelectorAll("[data-edges]"));
  var edges = [].slice.call(root.querySelectorAll("[data-edge]"));

  function fromHash() {
    var hash = location.hash.charAt(0) === "#" ? location.hash.slice(1) : location.hash;
    if (hash.indexOf("edge=") !== 0) return "";
    try {
      return decodeURIComponent(hash.slice(5));
    } catch (error) {
      return "";
    }
  }

  function edgeByKey(key) {
    for (var index = 0; index < edges.length; index += 1) {
      if (edges[index].getAttribute("data-edge") === key) return edges[index];
    }
    return null;
  }

  function paint(key) {
    var known = key && edgeByKey(key);
    var active = known ? key : "";
    edges.forEach(function (edge) {
      var on = edge.getAttribute("data-edge") === active;
      edge.setAttribute("aria-pressed", on ? "true" : "false");
      edge.classList.toggle("is-selected", on);
    });
    rows.forEach(function (row) {
      var keys = (row.getAttribute("data-edges") || "").split(/\s+/);
      row.hidden = Boolean(active) && keys.indexOf(active) === -1;
    });
    if (!status) return;
    if (!active) {
      status.textContent = "Показаны все пути";
      return;
    }
    var label = known.getAttribute("aria-label") || "выбранный переход";
    status.textContent = "Показаны пути через переход: " + label;
  }

  function choose(key, record) {
    paint(key);
    if (!record) return;
    var next = key ? "#edge=" + encodeURIComponent(key) : location.pathname + location.search;
    history.pushState({ edge: key || "" }, "", next);
  }

  edges.forEach(function (edge) {
    function toggle(event) {
      event.preventDefault();
      var key = edge.getAttribute("data-edge");
      choose(edge.getAttribute("aria-pressed") === "true" ? "" : key, true);
    }
    edge.addEventListener("click", toggle);
    edge.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" && event.key !== " ") return;
      toggle(event);
    });
  });

  var reset = document.getElementById("paths-reset");
  if (reset) {
    reset.addEventListener("click", function () {
      choose("", true);
    });
  }

  window.addEventListener("popstate", function () {
    paint(fromHash());
  });
  paint(fromHash());
})();
