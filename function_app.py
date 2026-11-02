import azure.functions as func
import logging
import os
import uuid
import json
from azure.storage.blob import BlobServiceClient, ContentSettings
from azure.cosmos import CosmosClient
from azure.core.exceptions import ResourceNotFoundError
from openai import OpenAI
from pipeline import extract_text, generate_guide, build_document

logging.getLogger("azure").setLevel(logging.WARNING)

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)

blob_service = BlobServiceClient.from_connection_string(os.environ['STORAGE_CONNECTION'])

open_ai_client = OpenAI(base_url = f"{os.environ['AOAI_ENDPOINT']}openai/v1/", api_key = os.environ['AOAI_KEY'])

cosmos_client = CosmosClient.from_connection_string(os.environ['COSMOS_CONNECTION'])
guides_container = cosmos_client.get_database_client('studyguides').get_container_client('guides')

@app.route(route="upload", methods=["POST"])
def upload(req: func.HttpRequest) -> func.HttpResponse:
    logging.info('Python HTTP trigger function processed a request.')

    #Retriving information from request
    class_name = req.params.get('class')
    file_name = req.params.get('filename')
    pdf_bytes = req.get_body()

    #Validate data
    if not class_name or not file_name:
        return func.HttpResponse(
            'HTTP request is missing class name or file name',
            status_code = 400
        )
    elif len(pdf_bytes) == 0 or not pdf_bytes.startswith(b"%PDF"):
        return func.HttpResponse(
            'HTTP request is missing body or is not a PDF',
            status_code = 400
        )
    elif "/" in class_name or "/" in file_name:
        return func.HttpResponse(
            'HTTP request cannot contain a forward slash',
            status_code = 400 
        ) 

    #Creating name for filepath
    name = f"{class_name}/{uuid.uuid4()}-{file_name}"

    #Instanciating blob client
    blob_client = blob_service.get_blob_client(container = "uploads", blob = name)

    #Tries uploading pdf bytes to blob, returns 202 if success and 500 if failed
    try:
        settings = ContentSettings(content_type = "application/pdf")
        blob_client.upload_blob(pdf_bytes, content_settings = settings)
        return func.HttpResponse(
            json.dumps({'blob': name,}),
            status_code = 202,
            mimetype="application/json"
        )
    except Exception:
        logging.exception("Upload failed")
        return func.HttpResponse(
            'Upload failed',
            status_code = 500
        )

def process_blob(blob_name: str) -> dict:

    #Instanciating blob client
    blob_client = blob_service.get_blob_client(container = "uploads", blob = blob_name)

    #Downloading PDF bytes from blob client
    downloaded_bytes = blob_client.download_blob().readall()

    #Extracting text using function from pipeline.py
    text = extract_text(downloaded_bytes)

    #Generating guide using function from pipeline.py with extracted text
    guide = generate_guide(open_ai_client, os.environ['AOAI_DEPLOYMENT'], text)

    #Adding metadata to guide for logging in cosmos with function from pipeline.py
    document = build_document(blob_name, guide, os.environ['AOAI_DEPLOYMENT'])

    #Upserting document to guides container in cosmos
    guides_container.upsert_item(document)

    return document

@app.blob_trigger(arg_name = 'myblob', path = 'uploads/{name}', connection = 'STORAGE_CONNECTION', source = 'EventGrid')
def process_upload(myblob: func.InputStream) -> None:

    #Removing prefix from blob name
    blob_name = myblob.name.removeprefix('uploads/')

    #Logging processing start
    logging.info(f'Started processing for {blob_name}')

    try:
        document = process_blob(blob_name)

        #Logging completed processing
        logging.info(f'Processed document. ID: {document['id']}, Title: {document['title']}')

    except ValueError as e:

        logging.exception(f'ValueError occured. {e}')
        return

    except Exception:

        logging.exception("Processing failed")
        raise