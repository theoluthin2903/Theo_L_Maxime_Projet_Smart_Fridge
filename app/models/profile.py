from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

Age = Annotated[int, Field(ge=1, le=120)]
Weight = Annotated[float, Field(ge=1, le=500, allow_inf_nan=False)]
Height = Annotated[float, Field(ge=30, le=260, allow_inf_nan=False)]
Sex = Literal["male", "female"]
Activity = Literal["sedentary", "light", "moderate", "intense"]
Goal = Literal["loss", "maintain", "gain"]


class ProfileUpdate(BaseModel):
    age: Optional[Age] = None
    weight: Optional[Weight] = None
    height: Optional[Height] = None
    sex: Optional[Sex] = None
    activity: Optional[Activity] = None
    goal: Optional[Goal] = None


class CompleteProfile(BaseModel):
    """Profil complet et valide, le seul à partir duquel on calcule des objectifs."""
    model_config = ConfigDict(from_attributes=True)

    age: Age
    weight: Weight
    height: Height
    sex: Sex
    activity: Activity
    goal: Goal


def is_complete_profile(user) -> bool:
    """Faux aussi pour un profil invalide enregistré avant l'ajout des contrôles."""
    try:
        CompleteProfile.model_validate(user)
    except ValidationError:
        return False
    return True


class ProfileOut(BaseModel):
    age: Optional[int] = None
    weight: Optional[float] = None
    height: Optional[float] = None
    sex: Optional[str] = None
    activity: Optional[str] = None
    goal: Optional[str] = None