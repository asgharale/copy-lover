// Reuse Django's translated headings for compact records.
document.addEventListener('DOMContentLoaded', () => {
  const timestamp = new Intl.DateTimeFormat('fa-IR', {
    timeZone:'Asia/Tehran', day:'numeric', month:'long', year:'numeric',
    hour:'2-digit', minute:'2-digit'
  });
  document.querySelectorAll('time.cl-time').forEach(el => {
    el.textContent = timestamp.format(new Date(el.dateTime));
  });
  for (const table of document.querySelectorAll('#result_list, .copylover-table table')) {
    const headings = Array.from(table.tHead.rows[0].cells, cell =>
      (cell.querySelector('.text') || cell).textContent.trim());
    for (const row of table.querySelectorAll('tbody tr.data-row, tr[data-route]')) {
      Array.from(row.cells).forEach((cell, i) => {
        if (headings[i]) cell.dataset.heading = headings[i];
      });
    }
    table.classList.add('cl-responsive');
  }
});
