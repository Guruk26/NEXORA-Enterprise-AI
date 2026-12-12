import os
import json
import boto3  # AWS SDK for Python, used here to talk to Amazon Bedrock
from dotenv import load_dotenv  # Loads environment variables from a .env file

# Load variables like AWS credentials and model IDs from the .env file into the environment
load_dotenv()

# Create a Bedrock Runtime client to send prompts and data to AI models on AWS
client = boto3.client(
    "bedrock-runtime",
    region_name=os.getenv("AWS_REGION"),
    aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
)

# --- Test 1: Amazon Titan Embeddings ---
# Convert sample text into a numerical vector (list of 1024 numbers) for search/similarity
embedding_response = client.invoke_model(
    modelId=os.getenv("BEDROCK_EMBED_MODEL"),
    body=json.dumps({
        "inputText": "Hello Amazon Bedrock",  # Text to convert into an embedding vector
        "dimensions": 1024,  # Desired length of the output vector
        "normalize": True  # Scale vector length to 1 for easier cosine similarity comparisons
    }),
    contentType="application/json",  # Tell Bedrock the request payload is JSON
    accept="application/json"  # Tell Bedrock we expect a JSON response
)

# Read the raw response stream, decode it as JSON, and extract the parsed dictionary
embedding_data = json.loads(
    embedding_response["body"].read()
)

# Print how many numbers are in the returned embedding vector (should be 1024)
print("Embedding dimension:", len(embedding_data["embedding"]))

# --- Test 2: Amazon Nova Lite ---
# Send a chat prompt using Bedrock's unified Converse API
chat_response = client.converse(
    modelId=os.getenv("BEDROCK_CHAT_MODEL"),
    messages=[
        {
            "role": "user",  # Message sent by the user
            "content": [
                {"text": "Explain RAG in one sentence."}  # Prompt asking for a brief explanation of RAG
            ]
        }
    ],
    inferenceConfig={"maxTokens": 200}  # Cap the model's reply length at 200 tokens
)

# Dig into the nested response structure to print the assistant's text reply
print(
    "Nova Response:",
    chat_response["output"]["message"]["content"][0]["text"]
)