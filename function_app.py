# Azure Functions app for the study guide pipeline: Upload, List, Get and Delete (HTTP) and Process (blob trigger).
#
# Sources:
#   Python v2 programming model:   https://learn.microsoft.com/en-us/azure/azure-functions/functions-reference-python
#   HTTP trigger and routes:       https://learn.microsoft.com/en-us/azure/azure-functions/functions-bindings-http-webhook-trigger
#   Function access keys:          https://learn.microsoft.com/en-us/azure/azure-functions/function-keys-how-to
#   Blob trigger (Event Grid):     https://learn.microsoft.com/en-us/azure/azure-functions/functions-event-grid-blob-trigger
#   Blob trigger reference:        https://learn.microsoft.com/en-us/azure/azure-functions/functions-bindings-storage-blob-trigger
#   Flex Consumption plan:         https://learn.microsoft.com/en-us/azure/azure-functions/flex-consumption-plan
#   Error handling and retries:    https://learn.microsoft.com/en-us/azure/azure-functions/functions-bindings-error-pages
#   Blob upload, download, delete: https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-upload-python
#                                  https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-download-python
#                                  https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-delete-python
#   Cosmos DB Python SDK:          https://learn.microsoft.com/en-us/azure/cosmos-db/quickstart-python
#   Cosmos DB ContainerProxy:      https://learn.microsoft.com/en-us/python/api/azure-cosmos/azure.cosmos.containerproxy
#   Cosmos DB partitioning:        https://learn.microsoft.com/en-us/azure/cosmos-db/partitioning
#   Azure OpenAI v1 endpoint:      https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/responses

import azure.functions as func
import logging
import os
import uuid
import json
from azure.storage.blob import BlobServiceClient, ContentSettings
from azure.cosmos import CosmosClient
from azure.core.exceptions import ResourceNotFoundError
from openai import OpenAI
from pipeline import generate_guide, build_document

logging.getLogger("azure").setLevel(logging.WARNING)

#Every HTTP route requires a function or host key. Source: https://learn.microsoft.com/en-us/azure/azure-functions/function-keys-how-to
app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)

blob_service = BlobServiceClient.from_connection_string(os.environ['STORAGE_CONNECTION'])

#OpenAI client pointed at the Azure OpenAI v1 route. Source: https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/responses
open_ai_client = OpenAI(base_url = f"{os.environ['AOAI_ENDPOINT']}openai/v1/", api_key = os.environ['AOAI_KEY'])

#Cosmos DB client and the guides container (partition key /class). Source: https://learn.microsoft.com/en-us/azure/cosmos-db/quickstart-python
cosmos_client = CosmosClient.from_connection_string(os.environ['COSMOS_CONNECTION'])
guides_container = cosmos_client.get_database_client('studyguides').get_container_client('guides')

#Source: https://learn.microsoft.com/en-us/azure/azure-functions/functions-bindings-http-webhook-trigger
@app.route(route="upload", methods=["POST"])
def upload(req: func.HttpRequest) -> func.HttpResponse:
    """Save an uploaded lecture PDF to Blob Storage so Process can turn it into a guide.

    Expects the class code and file name as query parameters and the raw PDF
    bytes as the request body. The blob is named {class}/{uuid}-{filename} in
    the uploads container. The class travels in the path because the path is
    all Process receives, and the uuid becomes the guide's id.

    Args:
        req: The HTTP request. Query parameters: class, filename. Body: the PDF.

    Returns:
        202 with {"blob": name} once the PDF is saved.
        400 if class or filename is missing, either contains "/", or the body
            is empty or does not start with %PDF.
        500 if the upload to Blob Storage fails.
    """
    logging.info('Python HTTP trigger function processed a request.')

    #Retrieving information from request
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

    #Instantiating blob client
    blob_client = blob_service.get_blob_client(container = "uploads", blob = name)

    #Tries uploading pdf bytes to blob, returns 202 if success and 500 if failed
    try:
        #Source: https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-upload-python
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

@app.route(route = 'guides', methods = ['GET'])
def list_guides(req: func.HttpRequest) -> func.HttpResponse:
    """List the guides stored for one class, newest first.

    Runs a single-partition query (the partition key is the class) that returns
    only the fields the page's guide list needs.

    Args:
        req: The HTTP request. Query parameter: class.

    Returns:
        200 with a JSON array of {id, title, created_at}, newest first
            ([] if the class has no guides yet).
        400 if class is missing.
        500 if the Cosmos DB query fails.
    """
    
    #Retrieving information from request
    class_name = req.params.get('class')
    
    #Validate data
    if not class_name:
        return func.HttpResponse(
            'HTTP request is missing class name',
            status_code = 400
        )

    try:
        #Querying cosmos db for all id's, titles, and created_at fields in class_name
        #Single-partition query, since the partition key is the class. Source: https://learn.microsoft.com/en-us/azure/cosmos-db/partitioning
        guides = list(guides_container.query_items(query = 'SELECT c.id, c.title, c.created_at FROM c ORDER BY c.created_at DESC', partition_key = class_name))

        return func.HttpResponse(
            json.dumps(guides),
            status_code = 200,
            mimetype = 'application/json'
        )

    except Exception:
        logging.exception("Cosmos DB query to list data in partition failed")
        return func.HttpResponse(
            'Cosmos DB query failed',
            status_code = 500
        )

@app.route(route = 'guides/{id}', methods = ['GET'])
def get_guide(req: func.HttpRequest) -> func.HttpResponse:
    """Return one whole study guide.

    A point read by id and partition key (the class), the cheapest read
    Cosmos DB offers.

    Args:
        req: The HTTP request. Route parameter: id. Query parameter: class.

    Returns:
        200 with the guide document as JSON, including Cosmos DB's own system
            fields such as _rid and _etag.
        400 if class is missing.
        404 if no guide has that id in that class.
        500 if the read fails for any other reason.
    """

    #Getting guide ID from http request
    guide_id = req.route_params.get('id')
    class_name = req.params.get('class')
    
    #Validate data
    if not class_name:
        return func.HttpResponse(
            'HTTP request is missing class name',
            status_code = 400
        )

    try:
        #Retrieve guide by searching for ID within class_name partition (point read)
        #Source: https://learn.microsoft.com/en-us/python/api/azure-cosmos/azure.cosmos.containerproxy
        guide = guides_container.read_item(item = guide_id, partition_key = class_name)
        return func.HttpResponse(
            json.dumps(guide),
            status_code = 200,
            mimetype = 'application/json'
        )

    except ResourceNotFoundError:
        logging.warning("Could not find guide.")
        return func.HttpResponse(
            "Could not find guide",
            status_code = 404
        )

    except Exception:
        logging.exception("Cosmos DB read failed.")
        return func.HttpResponse(
            "Cosmos DB read failed.",
            status_code = 500
        )

@app.route(route = 'guides/{id}', methods = ['DELETE'])
def delete_guide(req: func.HttpRequest) -> func.HttpResponse:
    """Delete a guide and the lecture PDF it was generated from.

    The PDF is deleted first and the guide last, so if the request fails
    partway through, the guide still records which blob to delete and the
    request can simply be retried. A PDF that is already gone is logged and
    ignored.

    Args:
        req: The HTTP request. Route parameter: id. Query parameter: class.

    Returns:
        204 once the guide, and its PDF if it still existed, are deleted.
        400 if class is missing.
        404 if no guide has that id in that class.
        500 if a delete fails for any other reason.
    """

    #Getting guide ID from http request
    guide_id = req.route_params.get('id')
    class_name = req.params.get('class')
    
    #Validate data
    if not class_name:
        return func.HttpResponse(
            'HTTP request is missing class name',
            status_code = 400
        )

    try:
        try:
            #Retrieve guide by searching for ID within class_name partition
            guide = guides_container.read_item(item = guide_id, partition_key = class_name)

        except ResourceNotFoundError:
            logging.warning("Could not find guide.")
            return func.HttpResponse(
                "Could not find guide",
                status_code = 404
            )

        try:

            #Deleting the uploaded PDF; a missing blob is not an error here. Source: https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-delete-python
            blob_service.get_blob_client(container = "uploads", blob = guide['source_blob']).delete_blob()

        except ResourceNotFoundError:

            logging.warning("Could not find blob to delete.")        

        #Deleting the guide last, so a failed request can be retried while the guide still records its blob
        #Source: https://learn.microsoft.com/en-us/python/api/azure-cosmos/azure.cosmos.containerproxy
        guides_container.delete_item(item = guide_id, partition_key = class_name)

        #204: deleted, nothing to return
        return func.HttpResponse(status_code = 204)

    except Exception:
        logging.exception("Deleting guide failed.")
        return func.HttpResponse(
            "Deleting guide failed.",
            status_code = 500
        )

def process_blob(blob_name: str) -> dict:
    """Turn one uploaded PDF into a stored study guide.

    Downloads the PDF, has the model generate the guide, adds the metadata,
    and upserts the result into Cosmos DB. Kept separate from the trigger so
    the pipeline can be called and tested directly, without Event Grid.

    Args:
        blob_name: The blob's name inside the uploads container,
            {class}/{uuid}-{filename}.

    Returns:
        The document that was written to Cosmos DB.

    Raises:
        Errors from Blob Storage, the model call and Cosmos DB are passed to
        the caller, for example ResourceNotFoundError if the blob does not
        exist, or RuntimeError if the model stops early or refuses.
    """

    #Instantiating blob client
    blob_client = blob_service.get_blob_client(container = "uploads", blob = blob_name)

    #Downloading PDF bytes from blob client. Source: https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-download-python
    downloaded_bytes = blob_client.download_blob().readall()

    #Generating guide using function from pipeline.py, sending the whole PDF so the model sees each page's text and image
    guide = generate_guide(open_ai_client, os.environ['AOAI_DEPLOYMENT'], downloaded_bytes, blob_name.split('/')[-1])

    #Adding metadata to guide for logging in cosmos with function from pipeline.py
    document = build_document(blob_name, guide, os.environ['AOAI_DEPLOYMENT'])

    #Upserting document to guides container in cosmos; the upload uuid as id makes Event Grid retries overwrite instead of duplicate
    #Source: https://learn.microsoft.com/en-us/python/api/azure-cosmos/azure.cosmos.containerproxy
    guides_container.upsert_item(document)

    return document

#Flex Consumption supports the blob trigger only with the Event Grid source. Sources:
#  https://learn.microsoft.com/en-us/azure/azure-functions/flex-consumption-plan
#  https://learn.microsoft.com/en-us/azure/azure-functions/functions-event-grid-blob-trigger
@app.blob_trigger(arg_name = 'myblob', path = 'uploads/{name}', connection = 'STORAGE_CONNECTION', source = 'EventGrid')
def process_upload(myblob: func.InputStream) -> None:
    """Generate a study guide whenever a new PDF lands in the uploads container.

    Runs on a blob trigger with the Event Grid source, the only blob trigger
    the Flex Consumption plan supports. Event Grid delivers each event at
    least once, and because process_blob upserts with the upload's uuid as the
    id, a repeat delivery overwrites the same guide instead of duplicating it.

    Args:
        myblob: The new blob. Its name arrives as uploads/{class}/{uuid}-{filename}.

    Raises:
        Exception: Any error other than ValueError is logged and re-raised, so
            the platform retries the event. A ValueError is logged and not
            retried, because it would fail the same way again.
    """

    #Removing prefix from blob name
    blob_name = myblob.name.removeprefix('uploads/')

    #Logging processing start
    logging.info(f'Started processing for {blob_name}')

    try:
        document = process_blob(blob_name)

        #Logging completed processing
        logging.info(f'Processed document. ID: {document['id']}, Title: {document['title']}')

    #Errors that would fail the same way again are logged and not retried; everything else is re-raised so the platform retries.
    #Source: https://learn.microsoft.com/en-us/azure/azure-functions/functions-bindings-error-pages
    except ValueError as e:

        logging.exception(f'ValueError occured. {e}')
        return

    except Exception:

        logging.exception("Processing failed")
        raise