(async () => {
  const date = new Intl.DateTimeFormat('fa-IR', {day:'numeric', month:'short', timeZone:'UTC'});
  const dayLabel = value => date.format(new Date(value));
  document.querySelectorAll('[data-number]').forEach(node => {
    node.textContent = Number(node.textContent).toLocaleString('fa-IR');
  });
  document.querySelectorAll('[data-date]').forEach(node => {
    node.textContent = dayLabel(node.dataset.date);
  });
  const selector = document.querySelector('#cl-route');
  if (!selector || !window.Chart) return;
  await document.fonts.ready;
  Chart.defaults.font.family = 'Vazirmatn, sans-serif';
  const read = id => JSON.parse(document.getElementById(id).textContent);
  const rows = read('cl-rows');
  const labels = read('cl-days').map(dayLabel);
  const series = [
    ['copied', 'کپی شده', '#0d9e89'], ['skipped', 'رد شده', '#e89a28'],
    ['pending', 'در جریان', '#818cf8'], ['failed', 'ناموفق', '#e34d71']
  ];
  const options = {
    maintainAspectRatio: false, locale: 'fa-IR', animation: false,
    plugins: {legend: {display: false}, tooltip: {rtl: true, textDirection: 'rtl'}}
  };
  const trend = new Chart(document.getElementById('cl-trend'), {
    type: 'bar',
    data: {labels, datasets: series.map(([,label,backgroundColor]) =>
      ({label, backgroundColor, data: [], borderRadius: 4, maxBarThickness: 44}))},
    options: {...options, scales: {
      x: {stacked: true, grid: {display: false}, ticks: {color: '#8491a8', maxRotation: 0}},
      y: {stacked: true, beginAtZero: true, ticks: {precision: 0, color: '#8491a8'},
          grid: {color: '#94a3b82a'}}
    }}
  });
  const share = new Chart(document.getElementById('cl-share'), {
    type: 'doughnut',
    data: {labels: series.map(s => s[1]), datasets: [
      {data: [], backgroundColor: series.map(s => s[2]), borderWidth: 0, spacing: 3}
    ]},
    options: {...options, cutout: '72%'}
  });
  function render() {
    const route = selector.value;
    const selected = rows.filter(r => !route || String(r.route) === route);
    const key = document.getElementById('cl-key');
    key.replaceChildren();
    series.forEach(([field, label, color], index) => {
      const daily = labels.map(() => 0);
      for (const row of selected) daily[row.day] += row[field];
      const total = daily.reduce((a,b) => a+b, 0);
      trend.data.datasets[index].data = daily;
      share.data.datasets[0].data[index] = total;
      const item = document.createElement('span');
      item.style.setProperty('--swatch', color);
      item.textContent = label + '  ' + total.toLocaleString('fa-IR');
      key.append(item);
    });
    document.querySelectorAll('.copylover-table tr[data-route]').forEach(row => {
      row.hidden = !!route && row.dataset.route !== route;
    });
    const counts = share.data.datasets[0].data;
    const total = counts.reduce((a,b) => a+b, 0);
    document.getElementById('cl-rate').textContent = total
      ? (counts[0]/total).toLocaleString('fa-IR', {style:'percent', maximumFractionDigits:1}) : '—';
    trend.update();
    share.update();
  }
  selector.addEventListener('change', render);
  render();
})();
