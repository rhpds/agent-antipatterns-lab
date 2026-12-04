(function () {
  'use strict';
  // Showroom's instructions pane is too narrow to read a diagram comfortably, so
  // each diagram also gets a link that opens it on its own in a new browser tab,
  // scaled to fit that window.
  function addOpenLink(diagram, svg) {
    var prev = diagram.previousElementSibling;
    if (prev && prev.classList.contains('lab-diagram-open')) return;
    var para = document.createElement('p');
    para.className = 'lab-diagram-open';
    var link = document.createElement('a');
    link.href = '#';
    link.textContent = 'Open this diagram in a new tab';
    link.addEventListener('click', function (event) {
      event.preventDefault();
      var copy = svg.cloneNode(true);
      copy.removeAttribute('style');
      copy.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
      var title = (document.querySelector('h1') || {}).textContent || 'Diagram';
      // Match the guide's text layout, or Mermaid's labels can wrap differently
      // and lose their last line.
      var html = '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>' +
        title.replace(/[<&]/g, '') + ' - diagram</title>' +
        '<style>*{box-sizing:border-box}html,body{margin:0;background:#fff}' +
        'body{padding:24px}p{hyphens:auto;overflow-wrap:break-word}' +
        'svg{display:block;width:100%;height:auto;max-height:calc(100vh - 48px)}</style>' +
        '</head><body>' + copy.outerHTML + '</body></html>';
      // A link the participant clicks opens even where pop-ups are blocked. The page
      // stays available for as long as the guide is open, so reloading it works.
      var url = URL.createObjectURL(new Blob([html], { type: 'text/html' }));
      var tab = document.createElement('a');
      tab.href = url;
      tab.target = '_blank';
      tab.rel = 'noopener';
      document.body.appendChild(tab);
      tab.click();
      tab.remove();
    });
    para.appendChild(link);
    diagram.before(para);
  }
  // Mermaid draws diagrams after the page loads and scales them down to the
  // pane's width, which leaves the text too small to read in Showroom's narrow
  // instructions pane. Give each diagram its natural size instead; the
  // container scrolls sideways when it's wider than the pane.
  function naturalSize(svg) {
    if (svg.dataset.labSized) return;
    var box = svg.viewBox && svg.viewBox.baseVal;
    if (!box || !box.width) return;
    svg.style.width = box.width + 'px';
    svg.style.height = box.height + 'px';
    svg.dataset.labSized = 'true';
    var diagram = svg.closest('.mermaid');
    addOpenLink(diagram, svg);
    var next = diagram.nextElementSibling;
    if (diagram.scrollWidth > diagram.clientWidth && !(next && next.classList.contains('lab-diagram-hint'))) {
      var hint = document.createElement('p');
      hint.className = 'lab-diagram-hint';
      hint.textContent = 'Scroll sideways to see the whole diagram.';
      diagram.after(hint);
    }
  }
  var observer = new MutationObserver(function () {
    var diagrams = document.querySelectorAll('.doc .mermaid');
    document.querySelectorAll('.doc .mermaid svg').forEach(naturalSize);
    // Stop watching once every diagram on the page has been sized.
    if (document.querySelectorAll('.doc .mermaid svg[data-lab-sized]').length === diagrams.length) {
      observer.disconnect();
    }
  });
  if (document.querySelector('.doc .mermaid')) {
    observer.observe(document.documentElement, { childList: true, subtree: true });
  }
})();
