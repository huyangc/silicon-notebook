from app.repositories.ports import GroupStorePort

PRESENTATION_ACCESS_GROUP_KEY = "presentation_access_group_id"


def has_presentation_group_membership(groups: GroupStorePort, user_id: str) -> bool:
    group_id = groups.get_feature_group_id(PRESENTATION_ACCESS_GROUP_KEY)
    return bool(group_id and groups.user_group_role(group_id, user_id) is not None)
