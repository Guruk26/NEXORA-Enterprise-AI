-- Stores uploaded/tracked files and their processing status per organization (tenant)
CREATE TABLE IF NOT EXISTS documents (
 id uuid PRIMARY KEY, -- Unique ID for each document
 tenant_id text NOT NULL, -- Organization/workspace ID this document belongs to
 title text NOT NULL, -- Human-readable document title
 owner_sub text NOT NULL, -- ID of the user who owns/uploaded the document
 allowed_groups text[] NOT NULL, -- List of user groups allowed to access this document
 s3_key text NOT NULL UNIQUE, -- Unique file path inside the AWS S3 bucket
 status text NOT NULL CHECK(status IN ('pending','processing','ready','failed','retired')), -- Current processing/lifecycle state of the file
 current_version integer NOT NULL DEFAULT 1, -- Latest version number of the document (starts at 1)
 created_at timestamptz NOT NULL DEFAULT now() -- Timestamp when the record was created (with time zone)
);

-- Speeds up queries filtering documents by tenant and status (e.g., finding 'ready' docs for a tenant)
CREATE INDEX IF NOT EXISTS documents_acl_idx ON documents(tenant_id,status);

-- Stores user ratings and comments on AI responses or system behavior
CREATE TABLE IF NOT EXISTS feedback (
 id bigserial PRIMARY KEY, -- Auto-incrementing large ID for each feedback entry
 tenant_id text NOT NULL, -- Organization/workspace ID where feedback was submitted
 actor text NOT NULL, -- User or identifier who gave the feedback
 rating integer NOT NULL CHECK(rating BETWEEN -1 AND 1), -- Score (-1 = thumbs down/bad, 0 = neutral, 1 = thumbs up/good)
 note text NOT NULL, -- Optional or required text comment explaining the feedback
 created_at timestamptz NOT NULL DEFAULT now() -- When the feedback was recorded
);

-- Stores a security/activity log of important actions taken in the system
CREATE TABLE IF NOT EXISTS audit_events (
 id bigserial PRIMARY KEY, -- Auto-incrementing large ID for each log event
 actor text NOT NULL, -- Who or what service performed the action
 tenant_id text NOT NULL, -- Organization/workspace ID the action happened in
 action text NOT NULL, -- Name of the action (e.g., document uploaded, approval granted)
 detail jsonb NOT NULL, -- Extra structured JSON details about what changed or happened
 created_at timestamptz NOT NULL DEFAULT now() -- When the action occurred
);

-- Speeds up fetching recent audit logs for a tenant, newest events first
CREATE INDEX IF NOT EXISTS audit_tenant_time ON audit_events(tenant_id,created_at DESC);

-- Tracks human-in-the-loop review requests that need manual approval
CREATE TABLE IF NOT EXISTS approvals (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), -- Auto-generated unique ID for each approval request
 tenant_id text NOT NULL, -- Organization/workspace ID this request belongs to
 requester text NOT NULL, -- User or system requesting approval
 question text NOT NULL, -- Question or item being reviewed for approval
 status text NOT NULL DEFAULT 'pending', -- Approval state (defaults to 'pending' until reviewed)
 reviewer text, -- Person who approved or rejected the request (empty until reviewed)
 created_at timestamptz NOT NULL DEFAULT now(), -- When the approval request was created
 reviewed_at timestamptz -- When a reviewer acted on it (empty until reviewed)
);

-- Speeds up finding approval requests for a tenant by status (such as listing 'pending' items)
CREATE INDEX IF NOT EXISTS approvals_tenant_idx ON approvals(tenant_id,status);

-- Persistent short-term conversation memory (Aurora, no local database).
CREATE TABLE IF NOT EXISTS chat_messages (
 id bigserial PRIMARY KEY, -- Auto-incrementing large ID for message ordering
 tenant_id text NOT NULL, -- Organization/workspace ID for the chat
 conversation_id uuid NOT NULL, -- ID grouping messages belonging to the same chat session
 role text NOT NULL CHECK(role IN ('user','assistant')), -- Who sent the message: the 'user' or the 'assistant' (AI)
 content text NOT NULL, -- Actual text of the message
 created_at timestamptz NOT NULL DEFAULT now() -- When the message was saved
);

-- Speeds up loading recent messages in a conversation for a tenant, newest first
CREATE INDEX IF NOT EXISTS chat_messages_session_idx ON chat_messages(tenant_id,conversation_id,id DESC);