from fastapi import APIRouter, Depends, Request, Response, status

from ..database.session import Db
from ..schemas.accounts import (
    AccountCreate,
    AccountOut,
    AccountUpdate,
    BrokerOut,
    CodeChallengeOut,
    CodeLoginFinish,
    CodeLoginSend,
    CodeLoginStart,
    LeverageOut,
    LeverageUpdate,
    LimitsOut,
    LimitsUpdate,
    LoginCallback,
    LoginPaste,
    LoginUrl,
    RevealedCredentials,
)
from ..schemas.envelope import Envelope
from ..services.access.auth import current_user, session_owner
from ..services.accounts import (
    account_limits,
    accounts,
    accounts_credentials,
    accounts_leverage,
    accounts_login,
)

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


@router.get("/brokers")
async def list_brokers() -> list[BrokerOut]:
    return await accounts.list_brokers()


@router.get("/accounts")
async def list_accounts(request: Request, db: Db) -> list[AccountOut]:
    return await accounts.list_accounts(request, db)


@router.post("/accounts", status_code=status.HTTP_201_CREATED)
async def create_account(body: AccountCreate, request: Request, db: Db) -> AccountOut:
    return await accounts.create_account(body, request, db)


@router.get("/accounts/{account_id}")
async def read_account(account_id: int, request: Request, db: Db) -> AccountOut:
    return await accounts.read_account(account_id, request, db)


@router.post("/accounts/{account_id}/credentials/reveal", dependencies=[Depends(session_owner)])
async def reveal_credentials(
    account_id: int, request: Request, response: Response, db: Db
) -> RevealedCredentials:
    return await accounts_credentials.reveal_credentials(account_id, request, response, db)


@router.patch("/accounts/{account_id}")
async def update_account(account_id: int, body: AccountUpdate, request: Request, db: Db) -> AccountOut:
    return await accounts.update_account(account_id, body, request, db)


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(account_id: int, request: Request, db: Db) -> None:
    return await accounts.delete_account(account_id, request, db)


@router.post("/accounts/{account_id}/disable")
async def disable_account(account_id: int, request: Request, db: Db) -> AccountOut:
    return await accounts.disable_account(account_id, request, db)


@router.post("/accounts/{account_id}/enable")
async def enable_account(account_id: int, request: Request, db: Db) -> AccountOut:
    return await accounts.enable_account(account_id, request, db)


@router.post("/accounts/{account_id}/login/manual")
async def start_manual_login(account_id: int, request: Request, db: Db) -> Envelope[LoginUrl]:
    return await accounts_login.start_manual_login(account_id, request, db)


@router.post("/broker-login/callback")
async def finish_manual_login(body: LoginCallback, request: Request, db: Db) -> Envelope[AccountOut]:
    return await accounts_login.finish_manual_login(body, request, db)


@router.post("/accounts/{account_id}/login/paste")
async def finish_pasted_login(
    account_id: int, body: LoginPaste, request: Request, db: Db
) -> Envelope[AccountOut]:
    return await accounts_login.finish_pasted_login(account_id, body, request, db)


@router.post("/accounts/{account_id}/login/code/start")
async def start_code_login(
    account_id: int, body: CodeLoginStart, request: Request, db: Db
) -> Envelope[CodeChallengeOut]:
    return await accounts_login.start_code_login(account_id, body, request, db)


@router.post("/accounts/{account_id}/login/code/send")
async def send_login_code(account_id: int, body: CodeLoginSend, request: Request, db: Db) -> Envelope[None]:
    return await accounts_login.send_login_code(account_id, body, request, db)


@router.post("/accounts/{account_id}/login/code/finish")
async def finish_code_login(
    account_id: int, body: CodeLoginFinish, request: Request, db: Db
) -> Envelope[AccountOut]:
    return await accounts_login.finish_code_login(account_id, body, request, db)


@router.post("/accounts/{account_id}/login/auto")
async def auto_login(account_id: int, request: Request, db: Db) -> Envelope[AccountOut]:
    return await accounts_login.auto_login(account_id, request, db)


@router.post("/accounts/{account_id}/session/check")
async def check_session(account_id: int, request: Request, db: Db) -> Envelope[AccountOut]:
    return await accounts_login.check_session(account_id, request, db)


@router.post("/accounts/{account_id}/logout")
async def logout_broker(
    account_id: int, request: Request, db: Db, force: bool = False
) -> Envelope[AccountOut]:
    return await accounts_login.logout_broker(account_id, request, db, force)


@router.get("/accounts/{account_id}/leverage")
async def read_leverage(account_id: int, request: Request, db: Db) -> Envelope[LeverageOut]:
    return await accounts_leverage.read_leverage(account_id, request, db)


@router.put("/accounts/{account_id}/leverage")
async def update_leverage(
    account_id: int, body: LeverageUpdate, request: Request, db: Db
) -> Envelope[LeverageOut]:
    return await accounts_leverage.update_leverage(account_id, body, request, db)


@router.get("/accounts/{account_id}/limits")
async def read_limits(account_id: int, request: Request, db: Db) -> LimitsOut:
    return await account_limits.read_limits(account_id, request, db)


@router.put("/accounts/{account_id}/limits")
async def update_limits(account_id: int, body: LimitsUpdate, request: Request, db: Db) -> LimitsOut:
    return await account_limits.update_limits(account_id, body, request, db)


@router.post("/accounts/{account_id}/limits/resume")
async def resume_account(account_id: int, request: Request, db: Db) -> LimitsOut:
    return await account_limits.resume_account(account_id, request, db)
