// Processing states are explicit records; method marks describe separate evidence.
const processingStates = window.paperProcessingStates ?? {};
const allowedStates = new Set(['finished', 'unfinished', 'recorded', 'unqualified']);
for (const row of document.querySelectorAll('.coverage-index tbody tr')) {
  const filename = row.querySelector('th a')?.getAttribute('href');
  const record = processingStates[filename];
  const state = allowedStates.has(record?.state) && record?.basis?.trim()
    ? record.state : 'unqualified';
  row.classList.add(`processing-${state}`);
}
