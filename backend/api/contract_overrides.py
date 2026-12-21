from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status

from ..database.session import Db
from ..schemas.contract_overrides import ContractOverrideIn, ContractOverrideOut, ContractOverridesOut
from ..services.access.auth import current_user
from ..services.instruments import contract_overrides

router = APIRouter(prefix="/api/contract-overrides", dependencies=[Depends(current_user)])


@router.get("")
async def list_contract_overrides(db: Db) -> ContractOverridesOut:
    return await contract_overrides.list_contract_overrides(db)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_contract_override(body: ContractOverrideIn, request: Request, db: Db) -> ContractOverrideOut:
    return await contract_overrides.create_contract_override(body, request, db)


@router.put("/{override_id}")
async def update_contract_override(
    override_id: int, body: ContractOverrideIn, request: Request, db: Db
) -> ContractOverrideOut:
    return await contract_overrides.update_contract_override(override_id, body, request, db)


@router.delete("/{override_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_contract_override(override_id: int, request: Request, db: Db) -> None:
    return await contract_overrides.delete_contract_override(override_id, request, db)
