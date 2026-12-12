// Simple single-workspace UI. No login, tokens, or user accounts.
// Shorthand helper to get a DOM element by its HTML `id`
const $ = id => document.getElementById(id);

// Single-workspace conversation identifier, not an authentication token.
// Reuse an existing conversation ID from sessionStorage or create a new random UUID
let conversationId = sessionStorage.getItem('nexora_conversation_id') || crypto.randomUUID();
sessionStorage.setItem('nexora_conversation_id', conversationId);

// Start a fresh chat session: generate a new ID, clear visible messages, and show a toast
$('newChat').onclick = () => {
  conversationId = crypto.randomUUID();
  sessionStorage.setItem('nexora_conversation_id', conversationId);
  $('messages').replaceChildren();
  toast('Started a new conversation');
};

// Show a temporary notification message in the bottom-right toast box for 4 seconds
const toast = msg => {
  const el = $('toast');
  el.textContent = msg;
  el.style.display = 'block';
  setTimeout(() => {
    el.style.display = 'none';
  }, 4000);
};

// Wrapper around `fetch` for JSON API requests; throws an Error if the HTTP status is not OK
const api = async (path, options = {}) => {
  const res = await fetch(path, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
  });
  const data = await res.json();
  if (!res.ok) throw Error(data.detail || 'Request failed');
  return data;
};

// Switch between the four main tabs ('chat', 'docs', 'approval', 'admin'), update the page heading,
// and refresh data for the selected tab
function view(name) {
  ['chat', 'docs', 'approval', 'admin'].forEach(x => {
    $(x + 'View').classList.toggle('hidden', x !== name);
    $(x + 'Tab').classList.toggle('active', x === name);
  });
  $('heading').textContent = {
    chat: "Ask your organization's knowledge",
    docs: 'Document management',
    approval: 'Approval requests',
    admin: 'Operational overview',
  }[name];
  if (name === 'docs') loadDocs();
  if (name === 'admin') loadMetrics();
  if (name === 'approval') loadApprovals();
}

// Wire up sidebar tab clicks and the manual approvals refresh button
$('chatTab').onclick = () => view('chat');
$('docsTab').onclick = () => view('docs');
$('adminTab').onclick = () => view('admin');
$('approvalTab').onclick = () => view('approval');
$('refreshApprovals').onclick = loadApprovals;

// Append a user or assistant message bubble to `#messages`, optionally with source citations and a Helpful button
function addMessage(content, kind, sources = []) {
  const el = document.createElement('div');
  el.className = 'message ' + kind;
  el.textContent = content;

  // Render expandable `<details>` source excerpts and a feedback button when sources are returned
  if (sources.length) {
    const wrap = document.createElement('div');
    wrap.className = 'sources';
    sources.forEach(s => {
      const d = document.createElement('details');
      const title = document.createElement('summary');
      title.textContent = `[${s.index}] ${s.title} — page ${s.page}`;
      const excerpt = document.createElement('p');
      excerpt.textContent = s.excerpt;
      d.append(title, excerpt);
      wrap.append(d);
    });
    el.append(wrap);

    // Send positive feedback (`rating: 1`) to the backend when clicked
    const feedback = document.createElement('button');
    feedback.textContent = '👍 Helpful';
    feedback.onclick = async () => {
      try {
        await api('/api/feedback', {
          method: 'POST',
          body: JSON.stringify({ rating: 1 }),
        });
        toast('Feedback saved');
      } catch (e) {
        toast(e.message);
      }
    };
    el.append(feedback);
  }

  $('messages').append(el);
  // Smoothly scroll the chat list down to show the newest message
  $('messages').scrollTo({ top: $('messages').scrollHeight, behavior: 'smooth' });
}

// Handle chat form submission: show user message + loading indicator, call `/api/chat`, and render reply
$('chatForm').onsubmit = async e => {
  e.preventDefault();
  const q = $('question').value.trim();
  if (!q) return;

  addMessage(q, 'user');
  $('question').value = '';
  addMessage('Searching approved documents...', 'assistant');
  const loading = $('messages').lastElementChild;

  try {
    const r = await api('/api/chat', {
      method: 'POST',
      body: JSON.stringify({ question: q, conversation_id: conversationId }),
    });
    loading.remove();
    addMessage(r.answer, 'assistant', r.sources);

    // If the request was held for human-in-the-loop review, add a shortcut button to open Approvals
    if (r.status === 'pending_approval') {
      const btn = document.createElement('button');
      btn.textContent = 'Review approval request →';
      btn.onclick = () => view('approval');
      $('messages').lastElementChild.append(btn);
    }
  } catch (err) {
    // Replace the temporary loading bubble with the error message if the request fails
    loading.textContent = err.message;
  }
};

// Fill the question box and focus it when a starter suggestion chip is clicked
document.querySelectorAll('[data-q]').forEach(b => {
  b.onclick = () => {
    $('question').value = b.dataset.q;
    $('question').focus();
  };
});

// Fetch uploaded documents from `/api/documents` and display their title, status, and version
async function loadDocs() {
  try {
    const r = await api('/api/documents');
    $('docs').replaceChildren(
      ...r.documents.map(d => {
        const row = document.createElement('div');
        row.textContent = `${d.title} — ${d.status} (v${d.current_version})`;
        return row;
      })
    );
  } catch (e) {
    $('docs').textContent = e.message;
  }
}

// Fetch workspace and guardrail metrics from the backend and pretty-print them as JSON
async function loadMetrics() {
  try {
    $('metrics').textContent = JSON.stringify(await api('/api/admin/metrics'), null, 2);
    $('guardrailMetrics').textContent = JSON.stringify(await api('/api/admin/guardrails'), null, 2);
  } catch (e) {
    $('metrics').textContent = e.message;
  }
}

// Handle document upload: check 10 MB size limit, get S3 presigned URL, PUT file to S3, then trigger indexing
$('uploadForm').onsubmit = async e => {
  e.preventDefault();
  const f = $('file').files[0];
  if (!f) return;
  if (f.size > 10485760) {
    toast('Maximum file size is 10 MB');
    return;
  }
  try {
    // Step 1: Ask backend for a temporary S3 upload URL and document ID
    const r = await api('/api/documents/uploads', {
      method: 'POST',
      body: JSON.stringify({ filename: f.name }),
    });
    // Step 2: Upload the raw file directly to S3 using HTTP PUT
    const up = await fetch(r.upload_url, {
      method: 'PUT',
      headers: r.headers,
      body: f,
    });
    if (!up.ok) throw Error('S3 upload failed');
    toast('Uploaded to S3. Processing document now...');

    // Step 3: Tell backend to process and index the uploaded file into Pinecone
    await api('/api/documents/complete', {
      method: 'POST',
      body: JSON.stringify({ document_id: r.document_id }),
    });
    toast('Document indexed in Pinecone!');
    loadDocs();
  } catch (err) {
    toast(err.message);
  }
};

// Admin approval workflow. DOM nodes use textContent (never untrusted innerHTML).
async function loadApprovals() {
  const root = $('approvalList');
  root.textContent = 'Loading approvals...';
  try {
    const response = await api('/api/approvals');
    if (!Array.isArray(response.approvals)) {
      throw Error('Unexpected API response: approvals list missing');
    }
    const approvals = response.approvals;

    // Count pending items and update the summary header
    const pending = approvals.filter(a => String(a.status).trim().toLowerCase() === 'pending').length;
    $('approvalSummary').textContent = `${pending} pending · ${approvals.length} total (most recent 100)`;
    root.replaceChildren();

    if (!approvals.length) {
      root.textContent = 'No approval requests yet. Try asking the chatbot to delete a document.';
      return;
    }

    // Build a card for each approval request
    for (const a of approvals) {
      const card = document.createElement('article');
      card.className = 'approval-card';

      const header = document.createElement('div');
      header.className = 'approval-header';
      const title = document.createElement('strong');
      title.textContent = a.question;
      const badge = document.createElement('span');
      badge.className = 'approval-status ' + a.status;
      badge.textContent = a.status;
      header.append(title, badge);
      card.append(header);

      const meta = document.createElement('p');
      meta.textContent = `Requested by ${a.requester} · ${new Date(a.created_at).toLocaleString()}`;
      card.append(meta);

      // Show Approve and Reject buttons only while the request is still pending
      if (String(a.status).trim().toLowerCase() === 'pending') {
        const actions = document.createElement('div');
        actions.className = 'approval-actions';
        for (const [label, approve] of [['Approve', true], ['Reject', false]]) {
          const button = document.createElement('button');
          button.textContent = label;
          button.className = approve ? 'approve-button' : 'reject-button';
          button.onclick = async () => {
            const decision = approve ? 'approve' : 'reject';
            if (
              !confirm(
                `Are you sure you want to ${decision} this request? This records a decision only and does not execute the requested action.`
              )
            ) {
              return;
            }
            button.disabled = true;
            try {
              const r = await api(`/api/approvals/${encodeURIComponent(a.id)}/decision`, {
                method: 'POST',
                body: JSON.stringify({ approve }),
              });
              toast(`Request ${r.status}. No action executed.`);
              await loadApprovals();
            } catch (e) {
              toast(e.message);
              button.disabled = false;
            }
          };
          actions.append(button);
        }
        card.append(actions);
      } else {
        // For already-reviewed requests, show who reviewed it and when
        const info = document.createElement('p');
        info.textContent = `Reviewed by ${a.reviewer || 'unknown'} · ${
          a.reviewed_at ? new Date(a.reviewed_at).toLocaleString() : ''
        } · No action executed`;
        card.append(info);
      }
      root.append(card);
    }
  } catch (e) {
    root.textContent = `Unable to load approvals: ${e.message}. Check /api/approvals and your Uvicorn terminal.`;
    console.error('Approvals loading failed:', e);
  }
}