// Display-only controls: the stored tables retain their original labels and values.
for (const row of document.querySelectorAll('article table tr')) {
  const label = row.querySelector('th');
  const value = row.querySelector('td');
  if (!label || !value || !/^SMILES\b/i.test(label.textContent.trim())) continue;
  // A plain SMILES may have an explanatory note after an em dash.
  // Leave unavailable, ambiguous and multiple-labelled representations alone.
  const match = value.textContent.trim().match(/^([^\s]+)(?:$| — )/);
  if (!match || !/^(?:\[|Br|Cl|[BCNOPSFIbcnops])/.test(match[1])) continue;
  if (!/^[A-Za-z0-9@+\-\[\]()=#$:\/\\.%*]+$/.test(match[1])) continue;
  const url = new URL('https://numpde.github.io/kemukle/show.html');
  url.searchParams.set('smiles', match[1]);
  const link = document.createElement('a');
  link.href = url.href;
  link.textContent = '↗';
  link.setAttribute('aria-label', 'View structure in Kemukle');
  link.title = 'View structure';
  link.className = 'smiles-viewer';
  link.target = '_blank';
  link.rel = 'noopener';
  value.append(' ', link);
}
