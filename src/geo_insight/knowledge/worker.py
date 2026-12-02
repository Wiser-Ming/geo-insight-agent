"""Private JSON-lines bridge to the existing read-only KB Python API."""
import asyncio
from contextlib import AsyncExitStack, redirect_stdout
import json
import os
from pathlib import Path
import sys

ALLOWED = {'search', 'methods', 'metrics', 'concepts', 'findings', 'doc', 'chunk', 'card', 'related', 'stats'}


async def serve():
    protocol = sys.stdout
    parser = service = None
    async with AsyncExitStack() as stack:
        for line in sys.stdin:
            try:
                request = json.loads(line)
                operation = request.get('operation')
                if operation not in ALLOWED:
                    protocol.write(json.dumps({'error': 'operation_not_allowed'}) + '\n')
                    protocol.flush()
                    continue
                with redirect_stdout(sys.stderr):
                    if parser is None:
                        home = Path(os.environ['GEO_KNOWLEDGE_HOME']).resolve(strict=True)
                        sys.path.insert(0, str(home))
                        from geo_kb.cli import build_parser
                        from geo_kb.service import KnowledgeService, search_card_catalog
                        parser = build_parser()
                    args = parser.parse_args([operation, *request['args']])
                    if operation in {'methods', 'metrics', 'concepts', 'findings'} and args.lexical:
                        result = search_card_catalog(args.query, args.kind, args.limit, tuple(args.category or ()))
                    else:
                        if service is None:
                            service = await stack.enter_async_context(KnowledgeService())
                        if operation == 'search':
                            result = await service.search_documents(args.query, limit=args.limit, mode=args.mode,
                                source_ids=args.source, doc_type=args.doc_type, language=args.language)
                        elif operation == 'chunk':
                            result = await service.get_source_chunk(args.chunk_id)
                        elif operation == 'card':
                            result = await service.get_card(args.card_id)
                        elif operation == 'doc':
                            result = await service.get_source_document(args.identifier)
                        elif operation == 'related':
                            result = await service.get_related_knowledge(args.card_id, limit=args.limit)
                        elif operation == 'stats':
                            result = await service.stats()
                        else:
                            method = {'methods': service.search_geo_methods, 'metrics': service.search_geo_metrics,
                                      'concepts': service.search_geo_concepts, 'findings': service.search_geo_findings}[operation]
                            result = await method(args.query, limit=args.limit)
                protocol.write(json.dumps({'result': result}, ensure_ascii=False) + '\n')
            except (Exception, SystemExit) as error:
                protocol.write(json.dumps({'error': type(error).__name__}) + '\n')
            protocol.flush()


if __name__ == '__main__':
    asyncio.run(serve())
