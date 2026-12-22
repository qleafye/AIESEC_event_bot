(function () {
  var fold = document.querySelector("details.product-fold");
  if (!fold || !window.matchMedia) return;
  if (window.matchMedia("(max-width: 800px)").matches) fold.removeAttribute("open");
})();
